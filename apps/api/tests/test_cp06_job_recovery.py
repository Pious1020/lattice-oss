"""CP-06 durable recovery contract for interrupted API jobs."""

from __future__ import annotations

import hashlib

from fastapi.testclient import TestClient

from api import main
from api.jobs import JobStore


def test_startup_recovers_only_running_jobs_and_preserves_index_sequence(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs" / "index.json")
    store.put("interrupted", {"id": "interrupted", "example": "example", "status": "running"})
    store.put("complete", {"id": "complete", "example": "example", "status": "finished"})
    interrupted_seq = store.get("interrupted")["seq"]
    complete_seq = store.get("complete")["seq"]
    monkeypatch.setattr(main, "STORE", store)

    with TestClient(main.app) as client:
        recovered = client.get("/runs/interrupted")
        assert recovered.status_code == 200
        recovered_job = recovered.json()
        assert recovered_job["status"] == "error"
        assert recovered_job["previous_status"] == "running"
        assert "no canonical checkpoint can be recovered" in recovered_job["recovery_reason"]
        assert recovered_job["error"] == recovered_job["recovery_reason"]
        assert recovered_job["seq"] == interrupted_seq
        assert {
            "run_dir",
            "worker_owner",
            "worker_epoch",
            "worker_active",
        }.isdisjoint(recovered_job)
        complete = store.get("complete")
        assert complete is not None
        assert client.get("/runs/complete").json() == main._public_run(complete)

        listed = client.get("/runs").json()["runs"]
        assert [job["id"] for job in listed] == ["complete", "interrupted"]
        assert store.get("complete")["seq"] == complete_seq

    restarted = JobStore(store.path)
    restarted_interrupted = restarted.get("interrupted")
    assert restarted_interrupted is not None
    assert main._public_run(restarted_interrupted) == recovered_job
    assert restarted.get("complete")["status"] == "finished"
    assert restarted.recover_running() == []


def test_synchronous_new_run_finishes_and_is_retrievable_after_recovery(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs" / "index.json")
    store.put("stale", {"id": "stale", "example": "example", "status": "running"})
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    monkeypatch.setattr(main, "_examples", lambda: ["example"])
    examples_root = (tmp_path / "examples").resolve()
    example_dir = examples_root / "example"
    example_dir.mkdir(parents=True)
    state_builder = example_dir / "state_builder.py"
    state_builder.write_text("def build_state(): return [], []\n")
    monkeypatch.setattr(main, "EXAMPLES_DIR", examples_root)

    def finish(
        run_id,
        example,
        inject_break,
        contract,
    ):
        assert example == "example"
        assert not inject_break
        assert contract["example_source_root"] == str(examples_root)
        assert contract["example_source_dir"] == str(example_dir)
        assert contract["run_dir"] == str(store.path.parent / f"api-{run_id}")
        assert contract["example_run_root"] == contract["run_dir"]
        assert contract["example_source_sha256"] == hashlib.sha256(
            state_builder.read_bytes()
        ).hexdigest()
        record = main.STORE.get(run_id)
        assert record is not None
        assert record["run_dir"] == contract["run_dir"]
        assert record["example_source_dir"] == contract["example_source_dir"]
        assert (
            record["example_source_sha256"]
            == contract["example_source_sha256"]
        )
        main.STORE.update(run_id, status="finished", state="complete", passed=True)

    monkeypatch.setattr(main, "_execute", finish)
    with TestClient(main.app) as client:
        response = client.post("/runs", json={"example": "example"})
        assert response.status_code == 202
        run_id = response.json()["run_id"]
        run = client.get(f"/runs/{run_id}")
        assert run.status_code == 200
        assert run.json()["status"] == "finished"
        assert run.json()["passed"] is True
        assert {"run_dir", "worker_owner", "worker_epoch", "worker_active"}.isdisjoint(
            run.json()
        )
        assert client.get("/runs/stale").json()["status"] == "error"

    restarted = JobStore(store.path)
    assert restarted.get(run_id)["status"] == "finished"
