"""Byte-bound geometry evidence must remain owned by its exact run/generation."""

from __future__ import annotations

import json
import os
from io import BytesIO
from pathlib import Path
import zipfile

os.environ["LATTICE_API_SYNC"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import main  # noqa: E402
from api.jobs import JobStore  # noqa: E402
from design_state import Artifact, StateStore  # noqa: E402


BRIEF = {
    "text": "USB-C enclosure with byte-bound geometry evidence",
    "params": {
        "connector_type": "usb_c",
        "connector_wall": "+x",
        "connector_center_u_mm": 0.0,
        "connector_center_z_mm": 8.0,
        "connector_clearance_mm": 0.5,
    },
}


@pytest.fixture
def api(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    with TestClient(main.app) as client:
        yield client, store


def _cutout_result(client: TestClient, run_id: str) -> dict:
    response = client.get(f"/runs/{run_id}/checks")
    assert response.status_code == 200, response.text
    return next(
        result
        for result in response.json()["results"]
        if result["check"] == "chk-postconditions"
        and result["measured"].get("kind") == "cutout_open"
    )


def test_facts_tamper_and_child_cross_resolution_fail_closed(api):
    client, store = api
    parent_id = client.post("/runs", json={"brief": BRIEF}).json()["run_id"]
    parent = client.get(f"/runs/{parent_id}").json()
    assert parent["status"] == "finished" and parent["passed"] is True
    assert {"run_dir", "worker_owner", "worker_epoch", "worker_active"}.isdisjoint(
        parent
    )

    child_response = client.post(
        f"/runs/{parent_id}/iterate",
        json={
            "parent_generation": parent["generation"],
            "edits": [
                {
                    "entity": "ifc-base-usb-c-port",
                    "field": "spec.cutout.center_u_mm",
                    "new": 8.0,
                }
            ],
        },
    )
    assert child_response.status_code == 202, child_response.text
    child_id = child_response.json()["run_id"]
    child = client.get(f"/runs/{child_id}").json()
    assert child["status"] == "finished" and child["passed"] is True
    assert {"run_dir", "worker_owner", "worker_epoch", "worker_active"}.isdisjoint(
        child
    )

    parent_result = _cutout_result(client, parent_id)
    child_result = _cutout_result(client, child_id)
    stored_parent = store.get(parent_id)
    stored_child = store.get(child_id)
    assert stored_parent is not None
    assert stored_child is not None
    parent_root = Path(stored_parent["run_dir"])
    child_root = Path(stored_child["run_dir"])
    assert parent_result["generation"]
    assert child_result["generation"]
    assert parent_result["generation"] != child_result["generation"] or (
        parent_root != child_root
    )
    assert parent_result["producer"].startswith(f"att-{parent_id}-")
    assert child_result["producer"].startswith(f"att-{child_id}-")

    parent_artifact_ids = {ref["artifact"] for ref in parent_result["evidence"]}
    child_artifact_ids = {ref["artifact"] for ref in child_result["evidence"]}
    assert parent_artifact_ids.isdisjoint(child_artifact_ids)
    assert all(ref["run"] == f"run-{parent_id}" for ref in parent_result["evidence"])
    assert all(ref["run"] == f"run-{child_id}" for ref in child_result["evidence"])
    assert all(
        ref["generation"] == child_result["generation"]
        for ref in child_result["evidence"]
    )
    assert {ref["artifact_kind"] for ref in child_result["evidence"]} == {
        "facts",
        "step",
        "stl",
    }

    package = client.get(f"/runs/{child_id}/package")
    assert package.status_code == 200
    with zipfile.ZipFile(BytesIO(package.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    packaged_result = next(
        result
        for result in manifest["validation_evidence"]
        if result["id"] == child_result["id"]
    )
    assert packaged_result["generation"] == child_result["generation"]
    assert packaged_result["evidence"] == child_result["evidence"]

    parent_state = StateStore(parent_root / "state")
    parent_entities = parent_state.restore_generation(parent["generation"])
    facts_ref = next(
        ref for ref in parent_result["evidence"] if ref["artifact_kind"] == "facts"
    )
    facts_artifact = next(
        entity
        for entity in parent_entities
        if isinstance(entity, Artifact) and entity.id == facts_ref["artifact"]
    )
    facts_path = parent_root / facts_artifact.path
    original_facts = facts_path.read_bytes()
    facts_path.write_bytes(original_facts + b"\nTAMPERED")

    tampered = client.get(f"/runs/{parent_id}/checks")
    assert tampered.status_code == 409
    assert "SHA-256" in tampered.text
    facts_path.write_bytes(original_facts)

    step_ref = next(
        ref for ref in parent_result["evidence"] if ref["artifact_kind"] == "step"
    )
    step_artifact = next(
        entity
        for entity in parent_entities
        if isinstance(entity, Artifact) and entity.id == step_ref["artifact"]
    )
    step_path = parent_root / step_artifact.path
    original_step = step_path.read_bytes()
    step_path.write_bytes(original_step + b"TAMPERED")
    geometry_tamper = client.get(f"/runs/{parent_id}/checks")
    assert geometry_tamper.status_code == 409
    assert "SHA-256" in geometry_tamper.text
    step_path.write_bytes(original_step)

    assert client.get(f"/runs/{child_id}/checks").status_code == 200
