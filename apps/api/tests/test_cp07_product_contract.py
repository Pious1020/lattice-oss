"""CP-07 release gate through the actual FastAPI product front door."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import zipfile

os.environ["LATTICE_API_SYNC"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import main  # noqa: E402
from api.jobs import JobStore  # noqa: E402
from design_state import Artifact, StateStore  # noqa: E402
from package_builder import verify_package  # noqa: E402


PARAMS = {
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
    "connector_type": "usb_c",
    "connector_wall": "+x",
    "connector_center_u_mm": -15.0,
    "connector_center_z_mm": 8.0,
    "connector_clearance_mm": 0.3,
    "vent_wall": "+x",
    "vent_count": 3,
    "vent_slot_width_mm": 4.0,
    "vent_slot_height_mm": 4.0,
    "vent_spacing_mm": 2.0,
    "vent_center_u_mm": 18.0,
    "vent_center_z_mm": 10.0,
    "vent_min_ligament_mm": 2.0,
    "component_height_mm": 6.0,
    "component_height_provenance": "user",
    "component_min_clearance_mm": 2.0,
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


def _brief(*, params=None, include_input=True):
    content = b"board_width_mm,board_height_mm,revision\n60,40,CP07-A\n"
    return {
        "text": "CP-07 verified enclosure product contract",
        "params": copy.deepcopy(params if params is not None else PARAMS),
        "input_artifacts": (
            [
                {
                    "filename": "cp07-board.csv",
                    "kind": "board_outline",
                    "content_base64": base64.b64encode(content).decode("ascii"),
                    "provenance": {"source": "cp07_fixture", "revision": "A"},
                }
            ]
            if include_input
            else []
        ),
    }


def _create(client: TestClient, brief: dict) -> tuple[str, dict]:
    response = client.post("/runs", json={"brief": brief})
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]
    run = client.get(f"/runs/{run_id}").json()
    assert run["status"] == "finished", run.get("error")
    assert run["generation"]
    assert {"run_dir", "worker_owner", "worker_epoch", "worker_active"}.isdisjoint(run)
    return run_id, run


def _requirement(checks: dict, requirement_id: str) -> dict:
    return next(item for item in checks["requirements"] if item["id"] == requirement_id)


def _tree_digest(path: Path) -> str:
    digest = hashlib.sha256()
    for file in sorted(item for item in path.rglob("*") if item.is_file()):
        digest.update(file.relative_to(path).as_posix().encode())
        digest.update(file.read_bytes())
    return digest.hexdigest()


def _iterate(client: TestClient, parent_id: str, generation: str, edit: dict):
    response = client.post(
        f"/runs/{parent_id}/iterate",
        json={"parent_generation": generation, "edits": [edit]},
    )
    assert response.status_code == 202, response.text
    child_id = response.json()["run_id"]
    child = client.get(f"/runs/{child_id}").json()
    assert child["status"] == "finished", child.get("error")
    assert child["parent"] == parent_id
    assert child["parent_generation"] == generation
    assert {"run_dir", "worker_owner", "worker_epoch", "worker_active"}.isdisjoint(
        child
    )
    return child_id, child


def test_cp07_complete_product_contract(api, monkeypatch):
    client, jobs, close_api = api
    input_bytes = b"board_width_mm,board_height_mm,revision\n60,40,CP07-A\n"
    parent_id, parent = _create(client, _brief())
    assert parent["passed"] is True
    assert parent["state"] == "PACKAGED"

    inputs = client.get(f"/runs/{parent_id}/inputs").json()
    assert inputs["generation"] == parent["generation"]
    assert inputs["inputs"][0]["sha256"] == hashlib.sha256(input_bytes).hexdigest()
    assert inputs["inputs"][0]["provenance"] == {
        "source": "cp07_fixture",
        "revision": "A",
        "transport": "api_inline_base64",
        "original_filename": "cp07-board.csv",
    }
    assert client.get(f"/runs/{parent_id}/inputs/cp07-board.csv").content == input_bytes

    checks_response = client.get(f"/runs/{parent_id}/checks")
    assert checks_response.status_code == 200, checks_response.text
    checks = checks_response.json()
    assert checks["generation"] == parent["generation"]
    for requirement_id in (
        "req-usb-c-access",
        "req-ventilation",
        "req-component-height",
    ):
        requirement = _requirement(checks, requirement_id)
        assert requirement["status"] == "pass"
        assert requirement["evidence"]
        result = requirement["evidence"][0]
        assert result["generation"]
        assert result["producer"]
        assert {ref["artifact_kind"] for ref in result["evidence"]} == {
            "facts",
            "step",
            "stl",
        }
        assert all(ref["run"] == f"run-{parent_id}" for ref in result["evidence"])

    usb = _requirement(checks, "req-usb-c-access")["evidence"][0]
    usb_probe = usb["measured"]["probe_results"][0]
    assert usb_probe["clear"] is True and usb_probe["intersection_mm3"] == 0.0
    vent = _requirement(checks, "req-ventilation")["evidence"][0]
    vent_probe = vent["measured"]["probe_results"][0]
    assert vent_probe["measured_count"] == 3
    assert vent_probe["measured_open_area_mm2"] == pytest.approx(48.0, abs=1e-6)
    assert vent_probe["ligament_lower_bound_mm"] >= 2.0
    height = _requirement(checks, "req-component-height")["evidence"][0]
    assert height["measured"]["actual_clearance_mm"] == pytest.approx(5.4)

    artifact_listing = client.get(f"/runs/{parent_id}/artifacts").json()
    assert artifact_listing["generation"] == parent["generation"]
    assert {"bom.csv", "report.md", "scene.json", "package.zip"} <= set(
        artifact_listing["artifacts"]
    )
    parts = client.get(f"/runs/{parent_id}/parts").json()["parts"]
    assert {part["disposition"] for part in parts} == {"print", "buy", "provided"}
    assert client.get(f"/runs/{parent_id}/report").status_code == 200
    scene = client.get(f"/runs/{parent_id}/scene").json()
    assert {node["id"] for node in scene["nodes"]} >= {"cmp-enc-base", "cmp-enc-lid"}
    assert any(item["check"] == "chk-component-height-envelope" for item in scene["validation"])
    assert client.get(f"/runs/{parent_id}/artifacts/bom.csv").content
    package_response = client.get(f"/runs/{parent_id}/package")
    assert package_response.status_code == 200
    stored_parent = jobs.get(parent_id)
    assert stored_parent is not None
    package_path = Path(stored_parent["package"])
    assert package_response.content == package_path.read_bytes()
    verify_package(package_path)
    with zipfile.ZipFile(package_path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["evidence_generation"]
    assert manifest["files_sha256"]
    assert any(item["check"] == "chk-component-height-envelope" for item in manifest["validation_evidence"])

    parent_state = StateStore(Path(stored_parent["run_dir"]) / "state")
    parent_generation_path = parent_state.root / "generations" / parent["generation"]
    parent_digest = _tree_digest(parent_generation_path)
    parent_report = client.get(f"/runs/{parent_id}/report").content

    unsafe_id, unsafe = _iterate(
        client,
        parent_id,
        parent["generation"],
        {
            "entity": "ifc-base-usb-c-port",
            "field": "spec.cutout.width_mm",
            "new": 4.0,
        },
    )
    assert unsafe["passed"] is False
    unsafe_checks = client.get(f"/runs/{unsafe_id}/checks").json()
    unsafe_usb = _requirement(unsafe_checks, "req-usb-c-access")
    assert unsafe_usb["status"] == "fail"
    unsafe_probe = unsafe_usb["evidence"][0]["measured"]["probe_results"][0]
    assert unsafe_probe["intersection_mm3"] > 0
    assert "obstruct" in unsafe_usb["evidence"][0]["message"]
    unsafe_artifacts = client.get(f"/runs/{unsafe_id}/artifacts").json()["artifacts"]
    assert "package.zip" not in unsafe_artifacts and "scene.json" not in unsafe_artifacts
    assert all(
        ref["run"] == f"run-{unsafe_id}"
        for ref in unsafe_usb["evidence"][0]["evidence"]
    )

    vent_bad_id, vent_bad = _iterate(
        client,
        parent_id,
        parent["generation"],
        {
            "entity": "ifc-base-ventilation",
            "field": "spec.center_u_mm",
            "new": 30.0,
        },
    )
    assert vent_bad["passed"] is False
    vent_bad_req = _requirement(
        client.get(f"/runs/{vent_bad_id}/checks").json(), "req-ventilation"
    )
    assert vent_bad_req["status"] == "fail"
    vent_bad_probe = vent_bad_req["evidence"][0]["measured"]["probe_results"][0]
    assert "wall" in vent_bad_probe["failure_message"]
    assert any(
        slot.get("error_code") == "cutout_out_of_wall_bounds"
        for slot in vent_bad_probe["slot_results"]
    )

    missing_params = copy.deepcopy(PARAMS)
    missing_params["component_height_mm"] = None
    missing_params.pop("component_height_provenance")
    missing_id, missing = _create(
        client, _brief(params=missing_params, include_input=False)
    )
    assert missing["passed"] is False
    missing_height = _requirement(
        client.get(f"/runs/{missing_id}/checks").json(), "req-component-height"
    )
    assert missing_height["status"] == "fail"
    assert "invalid height_mm evidence" in missing_height["evidence"][0]["message"]

    safe_id, safe = _iterate(
        client,
        parent_id,
        parent["generation"],
        {
            "entity": "ifc-base-usb-c-port",
            "field": "spec.cutout.width_mm",
            "new": 11.0,
        },
    )
    assert safe["passed"] is True
    assert safe["dirty"] and safe["reran_parts"]
    assert set(safe["invalidated_artifacts"]) == {
        "cad",
        "validation",
        "bom",
        "scene",
        "package",
    }
    safe_checks = client.get(f"/runs/{safe_id}/checks").json()
    safe_usb = _requirement(safe_checks, "req-usb-c-access")
    assert safe_usb["status"] == "pass"
    assert all(
        ref["run"] == f"run-{safe_id}"
        for ref in safe_usb["evidence"][0]["evidence"]
    )
    stored_safe = jobs.get(safe_id)
    assert stored_safe is not None
    safe_entities = StateStore(Path(stored_safe["run_dir"]) / "state").restore_generation(
        safe["generation"]
    )
    assert all(
        entity.run == f"run-{safe_id}"
        for entity in safe_entities
        if isinstance(entity, Artifact)
    )

    assert _tree_digest(parent_generation_path) == parent_digest
    assert client.get(f"/runs/{parent_id}/report").content == parent_report
    assert client.get(f"/runs/{parent_id}").json()["generation"] == parent["generation"]

    # Reconstruct the durable job store as an API restart would; every terminal
    # run and its exact pinned generation must reopen without inference.
    restarted_store = JobStore(jobs.path)
    close_api()
    monkeypatch.setattr(main, "STORE", restarted_store)
    with TestClient(main.app) as restarted:
        for run_id, expected_generation in (
            (parent_id, parent["generation"]),
            (unsafe_id, unsafe["generation"]),
            (safe_id, safe["generation"]),
        ):
            reopened = restarted.get(f"/runs/{run_id}").json()
            assert reopened["status"] == "finished"
            assert reopened["generation"] == expected_generation
            assert restarted.get(f"/runs/{run_id}/checks").status_code == 200
        index = restarted.get("/").text
        script = restarted.get("/app.js").text
    assert (
        'data-product-contract="brief-to-explicit-outcome-to-available-'
        'geometry-checks-and-artifacts"' in index
    )
    assert "brief-to-executable-cad-to-measured-proof" not in index
    assert "confirm-iteration" in index
    assert all(marker in script for marker in ("serverMessage", "detail", "error"))
