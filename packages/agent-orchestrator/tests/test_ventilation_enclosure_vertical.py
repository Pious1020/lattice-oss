"""Ventilation north star through brief intake, real CAD, API, and iteration."""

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


VENT_INTERFACE = "ifc-base-ventilation"
VENT_REQUIREMENT = "req-ventilation"

BRIEF = {
    "text": "Enclosure with separated USB-C and geometry-verified ventilation",
    "params": {
        "pcb_x_mm": 60.0,
        "pcb_y_mm": 40.0,
        "enclosure_height_mm": 20.0,
        "inner_clearance_mm": 12.0,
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
    },
}


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "STORE", JobStore(tmp_path / "jobs" / "index.json"))
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    with TestClient(main.app) as client:
        yield client


def _with_private_run_dir(run_id: str, public: dict) -> dict:
    record = main.STORE.get(run_id)
    assert record is not None
    return {**public, "run_dir": record["run_dir"]}


def _vent_evidence(client: TestClient, run_id: str, status: str) -> tuple[dict, dict]:
    response = client.get(f"/runs/{run_id}/checks")
    assert response.status_code == 200, response.text
    body = response.json()
    requirement = next(
        item for item in body["requirements"] if item["id"] == VENT_REQUIREMENT
    )
    assert requirement["status"] == status
    result = next(
        item
        for item in requirement["evidence"]
        if item["target"].get("interface") == VENT_INTERFACE
        and item["measured"].get("kind") == "vent_pattern_open"
    )
    assert result["status"] == status
    return result, result["measured"]["probe_results"][0]


def test_ventilation_executes_measures_and_iterates_from_exact_parent(api):
    parent_id = api.post("/runs", json={"brief": BRIEF}).json()["run_id"]
    parent = _with_private_run_dir(
        parent_id, api.get(f"/runs/{parent_id}").json()
    )
    assert parent["status"] == "finished" and parent["passed"] is True
    parent_report = api.get(f"/runs/{parent_id}/report").content

    result, probe = _vent_evidence(api, parent_id, "pass")
    assert probe["measured_count"] == 3
    assert probe["count_verified"] is True
    assert probe["measured_open_area_mm2"] == pytest.approx(48.0, abs=1e-6)
    assert probe["open_area_pass"] is True
    assert probe["ligament_lower_bound_mm"] >= 2.0
    assert probe["ligament_pass"] is True
    assert probe["protected_zones_clear"] is True
    assert probe["keepout_evidence"]["status"] == "pass"
    usb_zone = next(
        zone
        for zone in probe["protected_zone_results"]
        if zone["id"] == "zone-usb-c-interface"
    )
    assert usb_zone["require_material"] is False
    assert usb_zone["overlapping_slot_ids"] == []
    assert usb_zone["clear"] is True
    assert result["producer"].startswith(f"att-{parent_id}-")
    assert {ref["artifact_kind"] for ref in result["evidence"]} == {
        "facts",
        "step",
        "stl",
    }

    scene = api.get(f"/runs/{parent_id}/scene")
    assert scene.status_code == 200
    assert VENT_INTERFACE in scene.text and "measured_open_area_mm2" in scene.text
    package = api.get(f"/runs/{parent_id}/package")
    with zipfile.ZipFile(BytesIO(package.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert any(
        item["id"] == result["id"] and item["evidence"] == result["evidence"]
        for item in manifest["validation_evidence"]
    )

    unsafe_response = api.post(
        f"/runs/{parent_id}/iterate",
        json={
            "parent_generation": parent["generation"],
            "edits": [
                {
                    "entity": VENT_INTERFACE,
                    "field": "spec.center_u_mm",
                    "new": 30.0,
                }
            ],
        },
    )
    assert unsafe_response.status_code == 202, unsafe_response.text
    unsafe_id = unsafe_response.json()["run_id"]
    unsafe = _with_private_run_dir(
        unsafe_id, api.get(f"/runs/{unsafe_id}").json()
    )
    assert unsafe["status"] == "finished" and unsafe["passed"] is False
    failed_result, failed_probe = _vent_evidence(api, unsafe_id, "fail")
    assert failed_probe["clear"] is False
    assert "wall" in failed_probe["failure_message"]
    assert any(
        slot.get("error_code") == "cutout_out_of_wall_bounds"
        for slot in failed_probe["slot_results"]
    )
    unsafe_attempts = list(
        (Path(unsafe["run_dir"]) / "attempts" / "cmp-enc-base").glob("attempt-*")
    )
    assert len(unsafe_attempts) == 1
    assert all(ref["run"] == f"run-{unsafe_id}" for ref in failed_result["evidence"])

    safe_response = api.post(
        f"/runs/{parent_id}/iterate",
        json={
            "parent_generation": parent["generation"],
            "edits": [
                {
                    "entity": VENT_INTERFACE,
                    "field": "spec.center_u_mm",
                    "new": 16.0,
                }
            ],
        },
    )
    safe_id = safe_response.json()["run_id"]
    safe = _with_private_run_dir(safe_id, api.get(f"/runs/{safe_id}").json())
    assert safe["status"] == "finished" and safe["passed"] is True
    safe_result, safe_probe = _vent_evidence(api, safe_id, "pass")
    assert safe_probe["measured_count"] == 3
    assert all(ref["run"] == f"run-{safe_id}" for ref in safe_result["evidence"])

    reopened_parent = _with_private_run_dir(
        parent_id, api.get(f"/runs/{parent_id}").json()
    )
    assert reopened_parent["generation"] == parent["generation"]
    assert api.get(f"/runs/{parent_id}/report").content == parent_report
    assert Path(reopened_parent["run_dir"]) != Path(unsafe["run_dir"])
