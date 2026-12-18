"""North-star CP-06 browser/API lifecycle contract.

The API half executes real enclosure planning and generation.  The browser
half is intentionally a small static contract: no second frontend state
system or generation-selection implementation is reproduced in the test.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import zipfile
from io import BytesIO
from pathlib import Path

os.environ["LATTICE_API_SYNC"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import main  # noqa: E402
from api.jobs import JobStore  # noqa: E402
from design_state import Artifact, InputArtifact, PartSpec, StateStore  # noqa: E402


BRIEF = {
    "text": "Electronics enclosure for a customer-provided 60x40 mm board",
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
    store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    client = TestClient(main.app)
    client.__enter__()
    closed = False

    def close() -> None:
        nonlocal closed
        if not closed:
            client.__exit__(None, None, None)
            closed = True

    try:
        yield client, store, close
    finally:
        close()


def _tree_digest(path: Path) -> str:
    digest = hashlib.sha256()
    for file in sorted(candidate for candidate in path.rglob("*") if candidate.is_file()):
        digest.update(file.relative_to(path).as_posix().encode())
        digest.update(file.read_bytes())
    return digest.hexdigest()


def _select_dimension_edit(entities) -> tuple[PartSpec, str, float, float]:
    """Choose the same conservative real edit exercised by the CP-05 contract."""
    for needle in ("thickness", "height", "width", "_x_mm", "_y_mm"):
        for spec in (entity for entity in entities if isinstance(entity, PartSpec)):
            for key, old in spec.parameters.items():
                if needle in key and isinstance(old, (int, float)) and not isinstance(old, bool):
                    new = float(old) - 0.1 if float(old) > 0.2 else float(old) + 0.1
                    return spec, f"parameters.{key}", float(old), new
    raise AssertionError("enclosure generation has no editable numeric PartSpec dimension")


def _assert_outputs_are_owned_by_run(
    client: TestClient, store: JobStore, run_id: str
) -> dict[str, bytes]:
    """Exercise every user-facing output and bind each response to this run's files."""
    run = client.get(f"/runs/{run_id}").json()
    assert {"run_dir", "worker_owner", "worker_epoch", "worker_active"}.isdisjoint(run)
    stored_run = store.get(run_id)
    assert stored_run is not None
    run_root = Path(stored_run["run_dir"])
    artifact_dir = run_root / "artifacts"

    listing = client.get(f"/runs/{run_id}/artifacts")
    assert listing.status_code == 200, listing.text
    names = set(listing.json()["artifacts"])
    assert {"report.md", "scene.json", "bom.csv", "package.zip"} <= names
    assert listing.json()["generation"] == run["generation"]
    assert any(name.endswith(".step") for name in names)

    responses = {
        "report.md": client.get(f"/runs/{run_id}/report"),
        "scene.json": client.get(f"/runs/{run_id}/scene"),
        "bom.csv": client.get(f"/runs/{run_id}/artifacts/bom.csv"),
        "package.zip": client.get(f"/runs/{run_id}/package"),
    }
    for name, response in responses.items():
        assert response.status_code == 200, f"{name}: {response.text}"
        owned = artifact_dir / name
        assert owned.is_file()
        assert response.content == owned.read_bytes(), f"{name} did not resolve from {run_id}"

    assert "text/markdown" in responses["report.md"].headers["content-type"]
    assert responses["scene.json"].json()["nodes"]
    assert responses["bom.csv"].content
    assert zipfile.is_zipfile(BytesIO(responses["package.zip"].content))

    # Scene-referenced CAD lives in attempt directories rather than the flat
    # artifact directory.  Its public route must still resolve through this
    # run's pinned state, never through a parent's directory or timestamp.
    scene = responses["scene.json"].json()
    mesh_name = Path(next(node["mesh"] for node in scene["nodes"] if node.get("mesh"))).name
    mesh_response = client.get(f"/runs/{run_id}/artifacts/{mesh_name}")
    assert mesh_response.status_code == 200, mesh_response.text

    state = StateStore(run_root / "state")
    entities = state.restore_generation(run["generation"])
    matches = [
        entity
        for entity in entities
        if isinstance(entity, Artifact)
        and entity.run == f"run-{run_id}"
        and not entity.stale
        and Path(entity.path).name == mesh_name
    ]
    assert len(matches) == 1
    assert mesh_response.content == (run_root / matches[0].path).read_bytes()

    return {name: response.content for name, response in responses.items()} | {
        mesh_name: mesh_response.content
    }


def _assert_browser_contract(client: TestClient) -> None:
    """Require the browser to expose the API lifecycle without deriving truth."""
    index_response = client.get("/")
    script_response = client.get("/app.js")
    assert index_response.status_code == 200
    assert script_response.status_code == 200
    index = index_response.text
    script = script_response.text

    contracts = {
        "canonical brief editor": bool(re.search(r"<textarea\b", index, re.IGNORECASE)),
        "bounded artifact file input": bool(
            re.search(r"<input\b[^>]*\btype=[\"']file[\"']", index, re.IGNORECASE)
        ),
        "brief request payload": "brief" in script and "params" in script,
        "base64 input payload": "input_artifacts" in script and "content_base64" in script,
        "input provenance retrieval": all(
            marker in script for marker in ("/inputs", "sha256", "provenance")
        ),
        "exact parent generation selection": "parent_generation" in script,
        "child lineage and invalidation display": all(
            marker in script
            for marker in (
                "generation",
                "parent_generation",
                "dirty",
                "reran_parts",
                "invalidated_artifacts",
            )
        ),
        # Startup recovery already mirrors its recovery reason into ``error``;
        # the browser must also preserve FastAPI's preflight ``detail`` text.
        "actionable API errors": all(marker in script for marker in ("detail", "error")),
    }
    missing = [name for name, present in contracts.items() if not present]
    assert not missing, "browser CP-06 contract missing: " + ", ".join(missing)

    # Generation and artifact ownership stay server-authoritative.  The UI may
    # submit a selected generation ID, but must not inspect run directories or
    # construct immutable-generation paths itself.
    assert "generations/" not in script
    assert "run_dir" not in script


def test_canonical_brief_parent_child_browser_lifecycle(api, monkeypatch):
    client, store, close_api = api
    content = b"board outline,source=customer\n60,40\n"
    expected_sha = hashlib.sha256(content).hexdigest()
    provenance = {"source": "customer", "revision": "A"}

    create = client.post(
        "/runs",
        json={
            "brief": {
                **BRIEF,
                "input_artifacts": [
                    {
                        "filename": "board-outline.csv",
                        "kind": "board_outline",
                        "content_base64": base64.b64encode(content).decode("ascii"),
                        "provenance": provenance,
                    }
                ],
            }
        },
    )
    assert create.status_code == 202, create.text
    parent_id = create.json()["run_id"]

    status = client.get(f"/runs/{parent_id}/status")
    assert status.status_code == 200
    assert status.json()["status"] == "finished"
    parent = client.get(f"/runs/{parent_id}").json()
    assert {"run_dir", "worker_owner", "worker_epoch", "worker_active"}.isdisjoint(
        parent
    )
    assert parent["intake_kind"] == "brief"
    assert parent["passed"] is True
    assert parent["generation"]
    assert isinstance(parent["checks"], dict) and parent["checks"]
    assert isinstance(parent["failures"], list)

    edit_targets = client.get(f"/runs/{parent_id}/edit-targets")
    assert edit_targets.status_code == 200
    assert edit_targets.json()["generation"] == parent["generation"]
    assert any(
        target["entity"] and target["field"].startswith("parameters.")
        for target in edit_targets.json()["targets"]
    )

    expected_input = {
        "id": f"inp-{parent_id}-00",
        "kind": "board_outline",
        "filename": "board-outline.csv",
        "sha256": expected_sha,
        "provenance": {
            **provenance,
            "transport": "api_inline_base64",
            "original_filename": "board-outline.csv",
        },
    }
    parent_inputs = client.get(f"/runs/{parent_id}/inputs")
    assert parent_inputs.status_code == 200
    assert parent_inputs.json()["inputs"] == [expected_input]
    assert client.get(f"/runs/{parent_id}/inputs/board-outline.csv").content == content

    parent_outputs = _assert_outputs_are_owned_by_run(client, store, parent_id)
    stored_parent = store.get(parent_id)
    assert stored_parent is not None
    parent_state = StateStore(Path(stored_parent["run_dir"]) / "state")
    parent_entities = parent_state.restore_generation(parent["generation"])
    parent_generation_dir = parent_state.root / "generations" / parent["generation"]
    parent_before = _tree_digest(parent_generation_dir)
    spec, field, old, new = _select_dimension_edit(parent_entities)

    iterate = client.post(
        f"/runs/{parent_id}/iterate",
        json={
            "parent_generation": parent["generation"],
            "edits": [{"entity": spec.id, "field": field, "new": new}],
        },
    )
    assert iterate.status_code == 202, iterate.text
    child_id = iterate.json()["run_id"]
    child = client.get(f"/runs/{child_id}").json()
    assert {"run_dir", "worker_owner", "worker_epoch", "worker_active"}.isdisjoint(
        child
    )
    assert child["status"] == "finished", child
    assert child["passed"] is True
    assert child["input_artifacts"] == [expected_input["id"]]
    assert child["parent"] == parent_id
    assert child["parent_generation"] == parent["generation"]
    assert child["generation"]
    assert child["dirty"]
    assert child["reran_parts"]
    assert set(child["invalidated_artifacts"]) == {
        "cad",
        "validation",
        "bom",
        "scene",
        "package",
    }
    assert isinstance(child["checks"], dict) and child["checks"]
    assert isinstance(child["failures"], list)

    # Input evidence follows the design state into the child, while generated
    # result routes switch to child-owned files.
    child_inputs = client.get(f"/runs/{child_id}/inputs")
    assert child_inputs.status_code == 200
    # The stable input ID names its original ingestion run; iteration carries
    # the same immutable evidence forward rather than minting duplicate input.
    assert child_inputs.json()["inputs"] == [expected_input]
    assert client.get(f"/runs/{child_id}/inputs/board-outline.csv").content == content
    child_outputs = _assert_outputs_are_owned_by_run(client, store, child_id)
    stored_child = store.get(child_id)
    assert stored_child is not None
    child_root = Path(stored_child["run_dir"])
    parent_root = Path(stored_parent["run_dir"])
    assert child_root.resolve() != parent_root.resolve()
    assert child_outputs["package.zip"] != parent_outputs["package.zip"]

    child_state = StateStore(child_root / "state")
    edited = next(
        entity
        for entity in child_state.restore_generation(child["generation"])
        if entity.id == spec.id
    )
    key = field.removeprefix("parameters.")
    assert edited.parameters[key] == pytest.approx(new)
    original = next(
        entity
        for entity in parent_state.restore_generation(parent["generation"])
        if entity.id == spec.id
    )
    assert original.parameters[key] == pytest.approx(old)
    assert _tree_digest(parent_generation_dir) == parent_before
    assert _assert_outputs_are_owned_by_run(client, store, parent_id) == parent_outputs

    # Flat files are never downloadable unless the pinned generation owns a
    # unique, current Artifact with the same content hash.
    unregistered = child_root / "artifacts" / "unregistered.json"
    unregistered.write_text("{}", encoding="utf-8")
    assert client.get(f"/runs/{child_id}/artifacts/unregistered.json").status_code == 404
    child_report = child_root / "artifacts" / "report.md"
    child_report_bytes = child_report.read_bytes()
    child_report.write_text("tampered report", encoding="utf-8")
    tampered_report = client.get(f"/runs/{child_id}/report")
    assert tampered_report.status_code == 409
    assert "pinned-generation provenance" in tampered_report.json()["detail"]
    child_report.write_bytes(child_report_bytes)

    # Input downloads re-check both the canonical path and exact persisted
    # digest instead of trusting a filename reconstructed by the route.
    child_input_path = child_root / "inputs" / "board-outline.csv"
    child_input_path.write_bytes(b"tampered input")
    tampered_input = client.get(f"/runs/{child_id}/inputs/board-outline.csv")
    assert tampered_input.status_code == 409
    assert "pinned provenance" in tampered_input.json()["detail"]
    child_input_path.write_bytes(content)

    persisted_input = next(
        entity
        for entity in child_state.restore_generation(child["generation"])
        if isinstance(entity, InputArtifact)
    )
    unsafe_version = child_state.commit(
        "test fixture: generation corrupted after publication",
        changed=[persisted_input.id],
        author={"kind": "test", "name": "cp06-browser-lifecycle"},
    )
    unsafe_entity_path = (
        child_state.root
        / "generations"
        / unsafe_version.id
        / "entities"
        / f"{persisted_input.id}.json"
    )
    unsafe_entity = json.loads(unsafe_entity_path.read_text(encoding="utf-8"))
    unsafe_entity["path"] = "../escape"
    unsafe_entity_path.write_text(
        json.dumps(unsafe_entity, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    store.admin_update(
        child_id,
        reason="exercise unsafe persisted-input generation",
        generation=unsafe_version.id,
    )
    unsafe_download = client.get(f"/runs/{child_id}/inputs/escape")
    assert unsafe_download.status_code == 409
    assert "generation entity hash mismatch" in unsafe_download.json()["detail"]
    assert persisted_input.id in unsafe_download.json()["detail"]
    store.admin_update(
        child_id,
        reason="restore exact child generation after corruption fixture",
        generation=child["generation"],
    )

    # Both a preflight generation-selection failure and an executed bad edit
    # carry enough server detail for the browser to render a recovery action.
    missing_generation = client.post(
        f"/runs/{parent_id}/iterate",
        json={
            "parent_generation": "ver-does-not-exist",
            "edits": [{"entity": spec.id, "field": field, "new": new}],
        },
    )
    assert missing_generation.status_code == 409
    assert "no complete generation" in missing_generation.json()["detail"]
    assert "ver-does-not-exist" in missing_generation.json()["detail"]

    invalid_edit = client.post(
        f"/runs/{parent_id}/iterate",
        json={
            "parent_generation": parent["generation"],
            "edits": [{"entity": "missing-entity", "field": "text", "new": "invalid"}],
        },
    )
    assert invalid_edit.status_code == 202
    failed_child = client.get(f"/runs/{invalid_edit.json()['run_id']}").json()
    assert failed_child["status"] == "error"
    assert "unknown entity" in failed_child["error"].lower()

    # Reload the disk-backed index and enter a new API lifespan.  Finished
    # parent/child results remain addressable; only an actually interrupted job
    # is terminalized with an actionable explanation.
    store.put(
        "interrupted",
        {"id": "interrupted", "example": "electronics_enclosure", "status": "running"},
    )
    close_api()
    monkeypatch.setattr(main, "STORE", JobStore(store.path))
    with TestClient(main.app) as restarted:
        recovered = restarted.get("/runs/interrupted").json()
        assert recovered["status"] == "error"
        assert "Start a new run to retry" in recovered["recovery_reason"]
        assert restarted.get(f"/runs/{parent_id}/inputs").json()["inputs"] == [expected_input]
        assert restarted.get(f"/runs/{child_id}/scene").content == child_outputs["scene.json"]
        assert restarted.get(f"/runs/{child_id}/package").content == child_outputs["package.zip"]
        _assert_browser_contract(restarted)
