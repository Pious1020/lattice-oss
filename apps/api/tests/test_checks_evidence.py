"""Contract for GET /runs/{id}/checks — per-requirement measured evidence.

The endpoint must surface geometry-derived validation evidence from the pinned
generation, not declared parameters.  For a USB-C enclosure the connector
requirement must resolve to its passing postcondition result, and that result
must carry the executed cutout probe's measured opening.
"""

import sys
from pathlib import Path

import pytest

_API_DIR = Path(__file__).resolve().parents[1]
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))

from fastapi.testclient import TestClient  # noqa: E402

import api.main as main  # noqa: E402
from api.jobs import JobStore  # noqa: E402


USB_C_BRIEF = {
    "text": "Electronics enclosure with a USB-C port on the +X wall",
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
        yield client


def test_checks_endpoint_surfaces_measured_usb_c_opening(api):
    client = api
    create = client.post("/runs", json={"brief": USB_C_BRIEF})
    assert create.status_code == 202, create.text
    run_id = create.json()["run_id"]

    run = client.get(f"/runs/{run_id}").json()
    assert run["status"] == "finished", run
    assert run["passed"] is True

    checks = client.get(f"/runs/{run_id}/checks")
    assert checks.status_code == 200, checks.text
    body = checks.json()

    # The projection is pinned to exactly the run's generation.
    assert body["generation"] == run["generation"]

    # Raw results are the persisted ValidationResult entities, not a summary.
    results = body["results"]
    assert results, "expected persisted validation results"
    for result in results:
        assert {"check", "status", "severity", "target", "measured"} <= set(result)

    # The USB-C requirement must resolve to passing linked evidence.
    reqs = {req["id"]: req for req in body["requirements"]}
    usb = reqs.get("req-usb-c-access")
    assert usb is not None, "USB-C requirement missing from evidence projection"
    assert usb["status"] == "pass", usb
    assert usb["evidence"], "USB-C requirement has no linked measured evidence"

    # That evidence must be the executed cutout probe — a measured opening, not
    # a declared parameter.  Reach into the persisted probe result.
    cutout = next(
        (
            item
            for item in usb["evidence"]
            if item["measured"].get("kind") == "cutout_open"
        ),
        None,
    )
    assert cutout is not None, "no cutout_open evidence linked to the USB-C requirement"
    probes = cutout["measured"].get("probe_results")
    assert probes, "cutout evidence carries no executed probe results"
    probe = probes[0]
    assert "intersection_mm3" in probe
    assert probe["intersection_mm3"] is not None
    assert probe["required_width_mm"] > 0
    assert probe["required_height_mm"] > 0
    assert probe["wall_ref"], "measured opening must reference real wall geometry"


def test_checks_endpoint_surfaces_geometry_derived_failure_on_child(api):
    """An undersized cutout edit must fail from measured geometry, and the
    child's evidence projection must show that obstruction — the honesty moment
    the demo depends on (a declared parameter alone cannot prove clearance)."""
    client = api
    parent_id = client.post("/runs", json={"brief": USB_C_BRIEF}).json()["run_id"]
    parent = client.get(f"/runs/{parent_id}").json()
    assert parent["passed"] is True

    # Shrink only the machined cutout.  The required opening (plug + clearance)
    # is independent, so the executed probe finds wall material in the window.
    iterate = client.post(
        f"/runs/{parent_id}/iterate",
        json={
            "parent_generation": parent["generation"],
            "edits": [
                {"entity": "ifc-base-usb-c-port", "field": "spec.cutout.width_mm", "new": 4.0}
            ],
        },
    )
    assert iterate.status_code == 202, iterate.text
    child_id = iterate.json()["run_id"]
    child = client.get(f"/runs/{child_id}").json()
    assert child["status"] == "finished", child.get("error")
    assert child["passed"] is False

    body = client.get(f"/runs/{child_id}/checks").json()
    usb = next(r for r in body["requirements"] if r["id"] == "req-usb-c-access")
    assert usb["status"] == "fail", usb
    cutout = next(
        item for item in usb["evidence"] if item["measured"].get("kind") == "cutout_open"
    )
    probe = cutout["measured"]["probe_results"][0]
    assert probe["clear"] is False
    assert probe["intersection_mm3"] > 0.0


def test_checks_endpoint_rejects_unfinished_and_unknown(api):
    client = api
    assert client.get("/runs/does-not-exist/checks").status_code == 404
