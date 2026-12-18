"""CP-05 contract tests for iteration from an immutable parent generation.

These tests deliberately use the canonical brief API rather than a legacy
example.  They exercise the public HTTP boundary and then inspect the durable
state generations to prove lineage, immutability, and restart recovery.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path

os.environ["LATTICE_API_SYNC"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import history as history_api  # noqa: E402
from api import main  # noqa: E402
from api.jobs import JobStore  # noqa: E402
from design_state import (  # noqa: E402
    Artifact,
    BOMItem,
    Component,
    DesignBrief,
    DesignRun,
    PartSpec,
    Project,
    UserIteration,
    ValidationResult,
)
from design_state.store import StateStore  # noqa: E402


BRIEF = {
    "text": "Electronics enclosure for generic 60x40mm PCB",
    "params": {
        "pcb_x_mm": 60.0,
        "pcb_y_mm": 40.0,
        "pcb_thickness_mm": 1.6,
        "pcb_hole_pitch_x_mm": 50.0,
        "pcb_hole_pitch_y_mm": 32.0,
        "floor_thickness_mm": 2.0,
        "wall_thickness_mm": 2.0,
        "enclosure_height_mm": 20.0,
        "inner_clearance_mm": 12.0,
        "standoff_height_mm": 5.0,
        "standoff_od_mm": 7.0,
        "lid_thickness_mm": 2.0,
        "corner_inset_mm": 12.0,
        "fillet_mm": 3.0,
    },
}


@pytest.fixture
def api(tmp_path, monkeypatch):
    """Give every test a disk-backed, restartable API job index."""
    store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    with TestClient(main.app) as client:
        yield client, store


def _create_parent(
    client: TestClient, store: JobStore
) -> tuple[str, dict, StateStore, str]:
    response = client.post("/runs", json={"brief": BRIEF})
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]
    run = client.get(f"/runs/{run_id}").json()
    assert run["status"] == "finished", run
    assert run["intake_kind"] == "brief"
    assert run["history_status"] == "recorded"
    assert run["history_branch"] == "main"
    assert run["history_object_format"] in {"sha1", "sha256"}
    assert len(run["history_commit"]) in {40, 64}
    assert {"run_dir", "worker_owner", "worker_epoch", "worker_active"}.isdisjoint(run)

    stored_run = store.get(run_id)
    assert stored_run is not None
    state = StateStore(Path(stored_run["run_dir"]) / "state")
    latest = state.latest_generation()
    assert latest is not None
    return run_id, run, state, latest["version"]


def _tree_digest(path: Path) -> str:
    digest = hashlib.sha256()
    for file in sorted(p for p in path.rglob("*") if p.is_file()):
        digest.update(file.relative_to(path).as_posix().encode())
        digest.update(file.read_bytes())
    return digest.hexdigest()


def _dimension_edit(entities) -> tuple[PartSpec, str, float, float]:
    """Select a real numeric dimension while keeping the change conservative."""
    preferred = ("thickness", "height", "width", "_x_mm", "_y_mm")
    specs = [entity for entity in entities if isinstance(entity, PartSpec)]
    for needle in preferred:
        for spec in specs:
            for key, old in spec.parameters.items():
                if needle in key and isinstance(old, (int, float)) and not isinstance(old, bool):
                    new = float(old) - 0.1 if float(old) > 0.2 else float(old) + 0.1
                    return spec, f"parameters.{key}", float(old), new
    raise AssertionError("enclosure parent contains no editable numeric PartSpec dimension")


def _joint_stack_evidence(entities) -> dict[str, dict]:
    evidence = {}
    for entity in entities:
        if not isinstance(entity, Component) or entity.kind != "fastener":
            continue
        assert entity.fastener is not None
        stack = getattr(entity.fastener, "joint_stack", None)
        assert stack is not None, f"{entity.id} lacks persisted joint-stack evidence"
        evidence[entity.id] = stack.model_dump(mode="json")
    assert evidence, "enclosure state contains no persisted fastener joint stacks"
    return evidence


def test_api_iteration_restores_exact_parent_and_publishes_current_child(api, monkeypatch):
    client, store = api
    parent_id, parent, parent_state, parent_generation = _create_parent(client, store)
    parent_entities = parent_state.restore_generation(parent_generation)
    parent_generation_dir = parent_state.root / "generations" / parent_generation
    parent_before = _tree_digest(parent_generation_dir)
    parent_manifest_before = (parent_generation_dir / "MANIFEST.json").read_bytes()
    parent_brief = next(entity for entity in parent_entities if isinstance(entity, DesignBrief))
    parent_stacks = _joint_stack_evidence(parent_entities)
    spec, field, old, new = _dimension_edit(parent_entities)

    # The real brief iteration path must not fall back to any example's
    # state_builder.  Preserve importlib for unrelated controller imports while
    # making that one legacy behavior an immediate, diagnostic failure.
    original_loader = importlib.util.spec_from_file_location

    def reject_example_state_builder(name, location, *args, **kwargs):
        if Path(location).name == "state_builder.py":
            raise AssertionError("CP-05 iteration loaded a legacy example template")
        return original_loader(name, location, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "spec_from_file_location", reject_example_state_builder)
    response = client.post(
        f"/runs/{parent_id}/iterate",
        json={
            "parent_generation": parent_generation,
            "edits": [{"entity": spec.id, "field": field, "new": new}],
        },
    )
    assert response.status_code == 202, response.text
    child_id = response.json()["run_id"]
    child = client.get(f"/runs/{child_id}").json()
    assert child["status"] == "finished", child
    assert child["parent"] == parent_id
    assert child["parent_generation"] == parent_generation
    assert child["generation"]
    assert child["history_status"] == "recorded"
    assert child["history_branch"] == "main"
    child_history = client.get(
        f"/runs/{child_id}/history/commits/{child['history_commit']}"
    )
    assert child_history.status_code == 200, child_history.text
    assert child_history.json()["parents"] == [parent["history_commit"]]
    assert child["dirty"], "the edited dependency must have explicit invalidation evidence"
    assert child["reran_parts"], "a dimension edit must conservatively regenerate affected CAD"

    # Publishing the child must not alter even one byte of the selected parent.
    assert (parent_generation_dir / "MANIFEST.json").read_bytes() == parent_manifest_before
    assert _tree_digest(parent_generation_dir) == parent_before

    stored_child = store.get(child_id)
    assert stored_child is not None
    assert stored_child["history_allow_divergence_fallback"] is True
    child_state = StateStore(Path(stored_child["run_dir"]) / "state")
    child_entities = child_state.restore_generation(child["generation"])
    edited = next(entity for entity in child_entities if entity.id == spec.id)
    key = field.removeprefix("parameters.")
    assert edited.parameters[key] == pytest.approx(new)
    original = next(entity for entity in parent_state.restore_generation(parent_generation) if entity.id == spec.id)
    assert original.parameters[key] == pytest.approx(old)

    # Upstream intake and safety-critical mechanical facts survive losslessly.
    child_brief = next(entity for entity in child_entities if isinstance(entity, DesignBrief))
    assert child_brief.model_dump(mode="json") == parent_brief.model_dump(mode="json")
    assert _joint_stack_evidence(child_entities) == parent_stacks

    # The child has fresh CAD, validation, BOM, scene, and package entities;
    # none of its current artifact resolution is allowed to select stale state.
    child_artifacts = [entity for entity in child_entities if isinstance(entity, Artifact)]
    assert {artifact.kind for artifact in child_artifacts} >= {
        "step",
        "bom_csv",
        "scene_json",
        "package_zip",
    }
    assert child_artifacts and all(not artifact.stale for artifact in child_artifacts)
    assert any(isinstance(entity, ValidationResult) for entity in child_entities)
    assert any(isinstance(entity, BOMItem) for entity in child_entities)
    for check_name in ("chk-thread-engagement", "chk-bom-vs-used"):
        parent_checks = sorted(
            (
                check.status,
                json.dumps(check.target, sort_keys=True),
                json.dumps(check.measured, sort_keys=True),
            )
            for check in parent_entities
            if isinstance(check, ValidationResult) and check.check == check_name
        )
        child_checks = sorted(
            (
                check.status,
                json.dumps(check.target, sort_keys=True),
                json.dumps(check.measured, sort_keys=True),
            )
            for check in child_entities
            if isinstance(check, ValidationResult) and check.check == check_name
        )
        assert parent_checks, f"parent lacks persisted {check_name} evidence"
        assert child_checks == parent_checks
    for endpoint in ("scene", "package"):
        resolved = client.get(f"/runs/{child_id}/{endpoint}")
        assert resolved.status_code == 200, resolved.text

    # Both the job index and immutable generations remain recoverable after a
    # process restart (new objects, no in-memory registry dependency).
    restarted_jobs = JobStore(store.path)
    assert restarted_jobs.get(parent_id)["status"] == "finished"
    assert restarted_jobs.get(child_id)["generation"] == child["generation"]
    restarted_parent_record = restarted_jobs.get(parent_id)
    restarted_child_record = restarted_jobs.get(child_id)
    assert restarted_parent_record is not None
    assert restarted_child_record is not None
    restarted_parent = StateStore(Path(restarted_parent_record["run_dir"]) / "state")
    restarted_child = StateStore(Path(restarted_child_record["run_dir"]) / "state")
    assert restarted_parent.generation_manifest(parent_generation) is not None
    assert restarted_child.generation_manifest(child["generation"]) is not None

    # A history restore never rewinds either existing run. It verifies the
    # selected commit, forks a new named branch, and regenerates every derived
    # output under a fresh run identity.
    restore = client.post(
        f"/runs/{parent_id}/history/restore",
        json={"commit": parent["history_commit"], "branch": "restore/original"},
    )
    assert restore.status_code == 202, restore.text
    restored_id = restore.json()["run_id"]
    restored = client.get(f"/runs/{restored_id}").json()
    assert restored["status"] == "finished", restored
    assert restored["history_status"] == "recorded"
    assert restored["history_branch"] == "restore/original"
    assert restored["history_commit"] != parent["history_commit"]

    restored_record = store.get(restored_id)
    assert restored_record is not None
    restored_state = StateStore(Path(restored_record["run_dir"]) / "state")
    restored_entities = restored_state.verify_generation(restored["generation"])
    restored_runs = [entity for entity in restored_entities if isinstance(entity, DesignRun)]
    assert len(restored_runs) == 1
    restored_run = restored_runs[0]
    assert restored_run.trigger["kind"] == "history_restore"
    assert restored_run.trigger["history_commit"] == parent["history_commit"]
    assert restored_run.trigger["history_object_format"] == parent["history_object_format"]
    assert not any(isinstance(entity, UserIteration) for entity in restored_entities)
    restored_artifacts = [
        entity for entity in restored_entities if isinstance(entity, Artifact)
    ]
    assert restored_artifacts
    assert all(entity.run == f"run-{restored_id}" for entity in restored_artifacts)

    restored_commit = client.get(
        f"/runs/{restored_id}/history/commits/{restored['history_commit']}"
    )
    assert restored_commit.status_code == 200, restored_commit.text
    restored_commit_body = restored_commit.json()
    assert restored_commit_body["parents"] == [parent["history_commit"]]
    assert restored_commit_body["operation"] == "restore"
    assert (parent_generation_dir / "MANIFEST.json").read_bytes() == parent_manifest_before
    assert _tree_digest(parent_generation_dir) == parent_before


def test_iteration_fails_closed_when_selected_generation_lacks_joint_stack_evidence(
    api, monkeypatch
):
    client, store = api
    parent_id, _parent, state, complete_generation = _create_parent(client, store)
    complete_entities = state.restore_generation(complete_generation)
    original_digest = _tree_digest(state.root / "generations" / complete_generation)

    incomplete_entities = []
    removed = []
    for entity in complete_entities:
        if isinstance(entity, Component) and entity.kind == "fastener":
            assert entity.fastener is not None
            assert getattr(entity.fastener, "joint_stack", None) is not None
            entity = entity.model_copy(
                update={"fastener": entity.fastener.model_copy(update={"joint_stack": None})}
            )
            removed.append(entity.id)
        incomplete_entities.append(entity)
    assert removed, "test fixture must remove real persisted joint-stack evidence"

    state.save_many(incomplete_entities)
    incomplete = state.commit(
        "test fixture: deliberately incomplete mechanical evidence",
        changed=removed,
        author={"kind": "test", "name": "cp05-contract"},
    )
    assert incomplete.parent == complete_generation
    assert _tree_digest(state.root / "generations" / complete_generation) == original_digest

    # This contract test targets the controller's mechanical-evidence gate.
    # Make history temporarily unavailable so the separate exact-history-
    # generation admission gate does not intentionally reject this synthetic,
    # post-terminal fixture first.
    monkeypatch.setattr(
        history_api,
        "ensure_finished_history",
        lambda *_args, **_kwargs: {
            "history_status": "unavailable",
            "history_requires_regeneration": False,
            "history_error_code": "git_unavailable",
        },
    )

    spec, field, _old, new = _dimension_edit(incomplete_entities)
    response = client.post(
        f"/runs/{parent_id}/iterate",
        json={
            "parent_generation": incomplete.id,
            "edits": [{"entity": spec.id, "field": field, "new": new}],
        },
    )
    assert response.status_code == 202, response.text
    child = client.get(f"/runs/{response.json()['run_id']}").json()
    assert child["status"] in {"blocked", "error"}
    assert child["parent_generation"] == incomplete.id
    message = child.get("error") or child.get("blocked_reason") or ""
    assert "joint stack" in message.lower()
    assert any(word in message.lower() for word in ("persist", "evidence", "re-run", "rerun"))


def test_history_backed_iteration_rejects_an_unrecorded_older_generation(api, tmp_path):
    client, store = api
    run_root = tmp_path / "api-parent"
    state = StateStore(run_root / "state")
    project = Project(
        id="prj-generation-binding",
        title="Generation binding fixture",
        created_at="2026-07-17T00:00:00Z",
        job_class="electronics_enclosure",
        components=["cmp-shell"],
    )
    original_spec = PartSpec(
        id="spec-shell",
        component="cmp-shell",
        description="Stable mounting plate",
        must_satisfy_interfaces=[],
        template="plate",
        parameters={"width_mm": 10.0},
    )
    state.save_many([project, original_spec])
    older = state.commit(
        "Older editable generation",
        changed=[project.id, original_spec.id],
        author={"kind": "test", "name": "cp05-contract"},
    )
    terminal_spec = original_spec.model_copy(
        update={"parameters": {"width_mm": 12.0}}
    )
    terminal_generation = state.next_version_id()
    terminal_run = DesignRun(
        id="run-parent",
        project=project.id,
        result="success",
        final_version=terminal_generation,
    )
    state.save_many([terminal_spec, terminal_run])
    terminal = state.commit(
        "Recorded terminal generation",
        changed=[terminal_spec.id, terminal_run.id],
        author={"kind": "test", "name": "cp05-contract"},
    )
    assert terminal.id == terminal_generation
    store.put(
        "parent",
        {
            "id": "parent",
            "example": "electronics_enclosure",
            "status": "finished",
            "passed": True,
            "state": "PACKAGED",
            "run_dir": str(run_root),
            "generation": terminal.id,
            "intake_kind": "brief",
            "inject_break": False,
        },
    )
    history = client.get("/runs/parent/history")
    assert history.status_code == 200, history.text

    response = client.post(
        "/runs/parent/iterate",
        json={
            "parent_generation": older.id,
            "edits": [
                {
                    "entity": original_spec.id,
                    "field": "parameters.width_mm",
                    "new": 11.0,
                }
            ],
        },
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {
        "code": "history_generation_unrecorded",
        "parent_generation": older.id,
        "recorded_generation": terminal.id,
    }
    assert [record["id"] for record in store.list()] == ["parent"]
