import os

os.environ["LATTICE_API_SYNC"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import main  # noqa: E402
from api.jobs import JobStore  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "STORE", JobStore(tmp_path / "jobs" / "index.json"))
    with TestClient(main.app) as test_client:
        yield test_client


def test_validation_error_uses_detail_envelope(client):
    response = client.post("/runs", json={"example": 123})

    assert response.status_code == 422
    body = response.json()
    assert list(body) == ["detail"]
    assert body["detail"][0]["loc"] == ["body", "example"]
    assert body["detail"][0]["type"] == "string_type"


def test_missing_run_uses_detail_envelope(client):
    response = client.get("/runs/does-not-exist")

    assert response.status_code == 404
    assert response.json() == {"detail": "unknown run id"}
