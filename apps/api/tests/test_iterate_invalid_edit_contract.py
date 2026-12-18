import os

# Ensure API runs synchronously for testing
os.environ["LATTICE_API_SYNC"] = "1"

import importlib.util
import pytest
from fastapi.testclient import TestClient
from api.main import app, EXAMPLES_DIR

client = TestClient(app)
EXAMPLE = "camera_mount"


@pytest.fixture(scope="module", autouse=True)
def _activate_worker_runtime():
    # The API worker runtime starts in the app lifespan; entering the client
    # context activates it so module-level `client` requests can launch jobs.
    with TestClient(app):
        yield


def _start_run(example: str = EXAMPLE) -> str:
    r = client.post("/runs", json={"example": example})
    assert r.status_code == 202
    return r.json()["run_id"]


def _finish(run_id: str) -> dict:
    status = client.get(f"/runs/{run_id}/status").json()
    assert status["status"] == "finished"
    return client.get(f"/runs/{run_id}").json()


def _get_valid_entity_id() -> str:
    ex_dir = EXAMPLES_DIR / EXAMPLE
    spec = importlib.util.spec_from_file_location("sb_cm_probe", ex_dir / "state_builder.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    entities, _ = mod.build_state()
    return entities[0].id


def test_iterate_schema_missing_entity_rejected():
    """Verify that editing with missing entity in spec returns 422 validation error."""
    parent_id = _start_run()
    _finish(parent_id)

    edits = [{"field": "text", "new": "hello"}]
    r = client.post(f"/runs/{parent_id}/iterate", json={"edits": edits})
    assert r.status_code == 422


def test_iterate_schema_missing_field_rejected():
    """Verify that editing with missing field in spec returns 422 validation error."""
    parent_id = _start_run()
    _finish(parent_id)

    edits = [{"entity": "some-entity", "new": "hello"}]
    r = client.post(f"/runs/{parent_id}/iterate", json={"edits": edits})
    assert r.status_code == 422


def test_iterate_schema_missing_new_value_rejected():
    """Verify that editing with missing new value in spec returns 422 validation error."""
    parent_id = _start_run()
    _finish(parent_id)

    edits = [{"entity": "some-entity", "field": "text"}]
    r = client.post(f"/runs/{parent_id}/iterate", json={"edits": edits})
    assert r.status_code == 422


def test_iterate_schema_invalid_type_rejected():
    """Verify that edits parameter with non-list type returns 422 validation error."""
    parent_id = _start_run()
    _finish(parent_id)

    r = client.post(f"/runs/{parent_id}/iterate", json={"edits": "not-a-list"})
    assert r.status_code == 422


def test_iterate_unknown_entity_rejected():
    """Verify that an edit targeting a non-existent entity causes the child run to fail with error status."""
    parent_id = _start_run()
    _finish(parent_id)

    edits = [{"entity": "does-not-exist", "field": "text", "new": "hello"}]
    r = client.post(f"/runs/{parent_id}/iterate", json={"edits": edits})
    assert r.status_code == 202
    child_id = r.json()["run_id"]
    child = client.get(f"/runs/{child_id}").json()
    assert child["status"] == "error"
    assert "Unknown entity id" in child["error"]


def test_iterate_unknown_field_rejected():
    """Verify that an edit targeting a non-existent field on a valid entity causes the child run to fail."""
    parent_id = _start_run()
    _finish(parent_id)
    valid_entity_id = _get_valid_entity_id()

    edits = [{"entity": valid_entity_id, "field": "nonexistent_field", "new": "hello"}]
    r = client.post(f"/runs/{parent_id}/iterate", json={"edits": edits})
    assert r.status_code == 202
    child_id = r.json()["run_id"]
    child = client.get(f"/runs/{child_id}").json()
    assert child["status"] == "error"
    assert "has no field" in child["error"]


def test_iterate_unknown_nested_parameter_rejected():
    """Verify that an edit targeting a non-existent nested parameter causes the child run to fail."""
    parent_id = _start_run()
    _finish(parent_id)
    valid_entity_id = _get_valid_entity_id()

    edits = [{"entity": valid_entity_id, "field": "parameters.nonexistent_param", "new": 10.0}]
    r = client.post(f"/runs/{parent_id}/iterate", json={"edits": edits})
    assert r.status_code == 202
    child_id = r.json()["run_id"]
    child = client.get(f"/runs/{child_id}").json()
    assert child["status"] == "error"
    assert "has no field or key" in child["error"]
