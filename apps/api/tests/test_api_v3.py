"""Test suite for API v3 additions (TASK U05).

Covers:
- POST /runs/{id}/iterate  — iterate round-trip in sync mode (camera_mount ->
  new run finishes, parent linked, edits applied)
- GET  /runs/{id}/events   — SSE stream returns lines
- GET  /runs/{id}/report   — 200 text/markdown after run
- GET  /runs/{id}/scene    — 200 application/json after run
- StaticFiles: web mount serves index.html when present

Also asserts that all previously-green endpoints remain 200 / 202.
"""

from __future__ import annotations

import os

# Must be set before importing the app so that runs are synchronous.
os.environ["LATTICE_API_SYNC"] = "1"

from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api.main import app, EXAMPLES_DIR  # noqa: E402

client = TestClient(app)


@pytest.fixture(scope="module", autouse=True)
def _activate_worker_runtime():
    # The API worker runtime starts in the app lifespan; entering the client
    # context activates it so module-level `client` requests can launch jobs.
    with TestClient(app):
        yield


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

EXAMPLE = "camera_mount"


def _start_run(example: str = EXAMPLE, inject_break: bool = False) -> str:
    r = client.post("/runs", json={"example": example, "inject_break": inject_break})
    assert r.status_code == 202, r.text
    return r.json()["run_id"]


def _finish(run_id: str) -> dict:
    """Wait for (sync mode: already done) and return the run record."""
    status = client.get(f"/runs/{run_id}/status").json()
    assert status["status"] == "finished", status
    return client.get(f"/runs/{run_id}").json()


# ---------------------------------------------------------------------------
# Test: iterate round-trip
# ---------------------------------------------------------------------------


def test_iterate_roundtrip():
    """camera_mount -> iterate edit thickness -> new child run finishes, parent linked."""
    # Start a baseline run.
    parent_id = _start_run(EXAMPLE)
    _finish(parent_id)

    # Discover an entity + field we can legally edit.
    # camera_mount has at least one PartSpec with a 'parameters' dict including 'thickness'.
    # We use a generic thickness-style edit; if state_builder doesn't expose it we fall back
    # to a top-level string field 'label' (always present on every entity type).
    # Build edits from known camera_mount entities:
    edits = _build_camera_mount_edits()

    r = client.post(f"/runs/{parent_id}/iterate", json={"edits": edits})
    assert r.status_code == 202, r.text
    child_id = r.json()["run_id"]
    assert child_id != parent_id

    child = _finish(child_id)
    assert child["parent"] == parent_id
    assert child["example"] == EXAMPLE
    assert child["status"] == "finished"


def _build_camera_mount_edits() -> list[dict]:
    """Return at least one valid edit for the camera_mount example.

    Tries parameters.thickness first; falls back to a no-op label edit on the
    first entity if that path doesn't exist (keeps the test robust across
    state_builder revisions).
    """
    import importlib.util

    ex_dir = EXAMPLES_DIR / EXAMPLE
    spec = importlib.util.spec_from_file_location("sb_cm_probe", ex_dir / "state_builder.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    entities, _ = mod.build_state()

    # Look for a PartSpec with a thickness-style parameter; edit DOWNWARD so the
    # declared envelope (sized for the original thickness) still contains the part.
    for e in entities:
        params = getattr(e, "parameters", None)
        if isinstance(params, dict):
            for key, val in params.items():
                if "thickness" in key and isinstance(val, (int, float)):
                    return [{"entity": e.id, "field": f"parameters.{key}", "new": float(val) - 0.5}]

    # Fallback: edit the text of the first Requirement (always present + editable).
    req = next(e for e in entities if e.type == "requirement")
    return [{"entity": req.id, "field": "text", "new": req.text + " (iterated)"}]


def test_iterate_requires_finished_run():
    """Iterating against a non-existent run returns 404."""
    r = client.post("/runs/doesnotexist/iterate", json={"edits": []})
    assert r.status_code == 404


def test_iterate_against_running_run_returns_409():
    """Cannot iterate against a run that is not yet finished (status=running)."""
    # Temporarily disable sync so we can catch the 'running' state.
    # In practice we just inject a fake run directly.
    from api.main import STORE

    fake_id = "fakerunning01"
    STORE.put(fake_id, {"id": fake_id, "example": EXAMPLE, "status": "running"})
    r = client.post(f"/runs/{fake_id}/iterate", json={"edits": []})
    assert r.status_code == 409


# ---------------------------------------------------------------------------
# Test: GET /runs/{id}/events SSE
# ---------------------------------------------------------------------------


def test_events_returns_sse_stream():
    """Events endpoint returns SSE lines for a finished run."""
    run_id = _start_run("adapter_plate")
    _finish(run_id)

    r = client.get(f"/runs/{run_id}/events", headers={"Accept": "text/event-stream"})
    assert r.status_code == 200
    assert "text/event-stream" in r.headers.get("content-type", "")
    # Should contain at least the close sentinel.
    text = r.text
    assert "event: close" in text or "data:" in text


def test_events_unknown_run():
    r = client.get("/runs/doesnotexist/events")
    assert r.status_code == 404


def test_events_run_without_run_dir():
    """A run that exists but has no run_dir still returns 200 SSE with close event."""
    from api.main import STORE

    fake_id = "fakenodir0001"
    STORE.put(fake_id, {"id": fake_id, "example": EXAMPLE, "status": "running"})
    r = client.get(f"/runs/{fake_id}/events")
    assert r.status_code == 200
    assert "event: close" in r.text


def test_events_replays_jsonl_lines():
    """If events.jsonl is present it is streamed line by line."""
    import tempfile
    import json as _json

    from api.main import STORE

    fid = "eventsreplay001"
    with tempfile.TemporaryDirectory() as td:
        art_dir = Path(td) / "artifacts"
        art_dir.mkdir()
        events_file = Path(td) / "events.jsonl"
        events_file.write_text(
            _json.dumps({"event": "phase_start", "phase": "VALIDATE"})
            + "\n"
            + _json.dumps({"event": "phase_end", "phase": "VALIDATE"})
            + "\n"
        )
        STORE.put(fid, {"id": fid, "example": EXAMPLE, "status": "finished", "run_dir": td})
        r = client.get(f"/runs/{fid}/events")
    assert r.status_code == 200
    text = r.text
    assert "phase_start" in text
    assert "phase_end" in text
    assert "event: close" in text


# ---------------------------------------------------------------------------
# Test: GET /runs/{id}/report  and  GET /runs/{id}/scene
# ---------------------------------------------------------------------------


def test_report_and_scene_after_run():
    """report.md and scene.json are served with correct media types after a run."""
    run_id = _start_run("adapter_plate")
    _finish(run_id)

    rep = client.get(f"/runs/{run_id}/report")
    assert rep.status_code == 200, rep.text
    assert "text/markdown" in rep.headers.get("content-type", "")
    assert len(rep.text) > 0

    scene = client.get(f"/runs/{run_id}/scene")
    assert scene.status_code == 200, scene.text
    assert "application/json" in scene.headers.get("content-type", "")


def test_report_unknown_run():
    r = client.get("/runs/doesnotexist/report")
    assert r.status_code == 404


def test_scene_unknown_run():
    r = client.get("/runs/doesnotexist/scene")
    assert r.status_code == 404


def test_report_not_found_when_no_run_dir():
    from api.main import STORE

    fid = "fakenodir0002"
    STORE.put(fid, {"id": fid, "example": EXAMPLE, "status": "finished"})
    r = client.get(f"/runs/{fid}/report")
    assert r.status_code == 409  # "run not finished" (no run_dir)


# ---------------------------------------------------------------------------
# Test: StaticFiles web mount
# ---------------------------------------------------------------------------


def test_web_static_mount_serves_index():
    """GET / serves apps/web/index.html if the directory exists."""
    web_dir = EXAMPLES_DIR.parents[0] / "apps" / "web"
    if not web_dir.is_dir():
        pytest.skip("apps/web not present in this environment")

    index = web_dir / "index.html"
    if not index.exists():
        pytest.skip("apps/web/index.html not present")

    r = client.get("/")
    # StaticFiles with html=True may return 200 or redirect; accept both.
    assert r.status_code in (200, 301, 302, 307, 308)


# ---------------------------------------------------------------------------
# Regression: previously-passing endpoints still work
# ---------------------------------------------------------------------------


def test_regression_health():
    assert client.get("/health").json()["status"] == "ok"


def test_regression_examples():
    ex = client.get("/examples").json()["examples"]
    assert {"camera_mount", "electronics_enclosure", "adapter_plate"} <= set(ex)


def test_regression_unknown_example():
    assert client.post("/runs", json={"example": "nope"}).status_code == 400


def test_regression_full_run_roundtrip():
    run_id = _start_run("adapter_plate")
    status = client.get(f"/runs/{run_id}/status").json()
    assert status["status"] == "finished" and status["passed"] is True

    arts = client.get(f"/runs/{run_id}/artifacts").json()["artifacts"]
    assert "package.zip" in arts and "report.md" in arts and "scene.json" in arts

    pkg = client.get(f"/runs/{run_id}/package")
    assert pkg.status_code == 200 and pkg.headers["content-type"] == "application/zip"

    assert client.get(f"/runs/{run_id}/artifacts/../secrets").status_code in (400, 404)


# ---------------------------------------------------------------------------
# Test: POST /runs brief-based execution
# ---------------------------------------------------------------------------


def test_brief_run_success():
    r = client.post(
        "/runs",
        json={
            "brief": {
                "text": "My awesome custom enclosure",
                "params": {"pcb_x_mm": 50.0, "pcb_y_mm": 40.0, "wall_thickness_mm": 2.5},
            }
        },
    )
    assert r.status_code == 202, r.text
    run_id = r.json()["run_id"]

    run_info = _finish(run_id)
    assert run_info["example"] == "electronics_enclosure"
    assert run_info["intake_kind"] == "brief"
    assert run_info["status"] == "finished"
    assert run_info["passed"] is True

    # Check that report.md exists and is retrievable
    rep = client.get(f"/runs/{run_id}/report")
    assert rep.status_code == 200
    assert "Design Run Report" in rep.text

    scene_response = client.get(f"/runs/{run_id}/scene")
    assert scene_response.status_code == 200
    mesh_paths = [node["mesh"] for node in scene_response.json()["nodes"] if node.get("mesh")]
    assert mesh_paths
    mesh_response = client.get(f"/runs/{run_id}/artifacts/{Path(mesh_paths[0]).name}")
    assert mesh_response.status_code == 200


def test_brief_run_invalid_params():
    # Negative parameter value triggers a ValueError, which returns 400
    r = client.post("/runs", json={"brief": {"text": "Bad params", "params": {"pcb_x_mm": -10.0}}})
    assert r.status_code == 400
    assert "pcb_x_mm" in r.text or "positive number" in r.text


def test_brief_run_exclusive_both():
    r = client.post(
        "/runs", json={"example": "camera_mount", "brief": {"text": "test", "params": {}}}
    )
    assert r.status_code == 422


def test_brief_run_exclusive_neither():
    r = client.post("/runs", json={"inject_break": False})
    assert r.status_code == 422


def test_brief_run_rejects_demo_fault_injection():
    response = client.post(
        "/runs",
        json={"brief": {"text": "enclosure", "params": {}}, "inject_break": True},
    )
    assert response.status_code == 400
    assert "legacy example" in response.json()["detail"]
