import os

os.environ["LATTICE_API_SYNC"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api.main import app  # noqa: E402

client = TestClient(app)


@pytest.fixture(scope="module", autouse=True)
def _activate_worker_runtime():
    # The API worker runtime starts in the app lifespan; entering the client
    # context activates it so module-level `client` requests can launch jobs.
    with TestClient(app):
        yield


def test_health_and_examples():
    assert client.get("/health").json()["status"] == "ok"
    ex = client.get("/examples").json()["examples"]
    assert {"camera_mount", "electronics_enclosure", "adapter_plate"} <= set(ex)


def test_unknown_example_rejected():
    assert client.post("/runs", json={"example": "nope"}).status_code == 400


def test_full_run_roundtrip():
    r = client.post("/runs", json={"example": "adapter_plate"})
    assert r.status_code == 202
    run_id = r.json()["run_id"]

    status = client.get(f"/runs/{run_id}/status").json()
    assert status["status"] == "finished" and status["passed"] is True
    assert status["tier"] == "proven"
    assert status["state"] == "RunState.PACKAGED" or "PACKAGED" in status["state"]

    arts = client.get(f"/runs/{run_id}/artifacts").json()["artifacts"]
    assert "package.zip" in arts and "report.md" in arts and "scene.json" in arts

    pkg = client.get(f"/runs/{run_id}/package")
    assert pkg.status_code == 200 and pkg.headers["content-type"] == "application/zip"

    assert client.get(f"/runs/{run_id}/artifacts/../secrets").status_code in (400, 404)
    # iterate is implemented now: a bodyless POST fails schema validation
    assert client.post(f"/runs/{run_id}/iterate").status_code == 422


def test_noncanonical_camera_mount_with_complete_evidence_is_proven():
    response = client.post("/runs", json={"example": "camera_mount"})
    assert response.status_code == 202
    status = client.get(f"/runs/{response.json()['run_id']}/status").json()

    assert status["status"] == "finished"
    assert status["passed"] is True
    assert status["tier"] == "proven"
    assert client.get(f"/runs/{response.json()['run_id']}/scene").json()["tier"] == "proven"
    assert (
        "Validation tier: **PROVEN**"
        in client.get(f"/runs/{response.json()['run_id']}/report").text
    )


def test_break_run_repairs_and_finishes():
    r = client.post("/runs", json={"example": "adapter_plate", "inject_break": True})
    run_id = r.json()["run_id"]
    body = client.get(f"/runs/{run_id}").json()
    assert body["status"] == "finished" and body["passed"] is True
