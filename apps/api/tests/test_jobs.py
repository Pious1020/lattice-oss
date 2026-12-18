import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def test_jobstore_persistence(tmp_path):
    from api.jobs import JobStore

    store_file = tmp_path / "index.json"

    # Instance 1
    store1 = JobStore(store_file)
    store1.put("run1", {"id": "run1", "status": "running"})
    assert store1.get("run1")["status"] == "running"

    # Instance 2 (round-trip)
    store2 = JobStore(store_file)
    assert store2.get("run1")["status"] == "running"


def test_jobstore_admin_update_survives_reload(tmp_path):
    from api.jobs import JobStore

    store_file = tmp_path / "index.json"

    # Instance 1
    store1 = JobStore(store_file)
    store1.put("run2", {"id": "run2", "status": "running"})
    store1.admin_update(
        "run2", reason="test fixture completes inactive run", status="finished", passed=True
    )

    # Instance 2
    store2 = JobStore(store_file)
    run2 = store2.get("run2")
    assert run2["status"] == "finished"
    assert run2["passed"] is True


def test_legacy_update_requires_worker_context_and_admin_cannot_bypass_lease(tmp_path):
    from api.jobs import JobStore, JobStoreError

    store = JobStore(tmp_path / "index.json")
    store.put("run1", {"id": "run1", "status": "running"})

    with pytest.raises(JobStoreError, match="requires an active worker context"):
        store.update("run1", status="finished")

    lease = store.claim_worker("run1", "process-a")
    with pytest.raises(JobStoreError, match="active worker"):
        store.admin_update(
            "run1", reason="operator attempted override", status="finished"
        )

    assert store.get("run1")["status"] == "running"
    assert store.update_owned(lease, status="finished")


def test_admin_update_rejects_unknown_runs_and_protected_fields(tmp_path):
    from api.jobs import JobStore, JobStoreError

    store = JobStore(tmp_path / "index.json")
    with pytest.raises(JobStoreError, match="unknown run"):
        store.admin_update("missing", reason="fixture setup", status="error")

    store.put("run1", {"id": "run1", "status": "finished"})
    with pytest.raises(JobStoreError, match="protected fields: worker_epoch"):
        store.admin_update("run1", reason="fixture setup", worker_epoch=99)


def _example_contract_record(tmp_path):
    from api.jobs import (
        EXAMPLE_EXECUTION_CONTRACT_VERSION,
        example_execution_contract_digest,
    )

    source_root = (tmp_path / "examples").resolve()
    run_root = (tmp_path / "runs" / "api-contract-run").resolve()
    record = {
        "id": "contract-run",
        "status": "queued",
        "example": "adapter_plate",
        "inject_break": False,
        "intake_kind": "example",
        "run_dir": str(run_root),
        "example_contract_required": True,
        "example_contract_version": EXAMPLE_EXECUTION_CONTRACT_VERSION,
        "example_source_root": str(source_root),
        "example_source_dir": str(source_root / "adapter_plate"),
        "example_source_sha256": "a" * 64,
        "example_run_root": str(run_root),
    }
    record["example_contract_digest"] = example_execution_contract_digest(record)
    return record


def test_example_contract_is_complete_digest_bound_and_immutable(tmp_path):
    from api.jobs import JobStore, JobStoreError

    store = JobStore(tmp_path / "index.json")
    record = _example_contract_record(tmp_path)
    store.put(record["id"], record)

    with pytest.raises(JobStoreError, match="protected fields"):
        store.admin_update(
            record["id"],
            reason="must not rewrite admitted source",
            example_source_root=str(tmp_path / "other"),
        )

    lease = store.claim_worker(record["id"], "worker")
    with pytest.raises(JobStoreError, match="protected fields"):
        store.update_owned(lease, example_contract_digest="0" * 64)
    with pytest.raises(JobStoreError, match="invalid example execution contract"):
        store.update_owned(lease, run_dir=str(tmp_path / "escaped"))

    persisted = store.get(record["id"])
    assert persisted is not None
    assert persisted["example_contract_digest"] == record["example_contract_digest"]
    assert persisted["run_dir"] == record["run_dir"]


def test_required_example_contract_cannot_be_stripped_or_digest_tampered(tmp_path):
    from api.jobs import JobStore, JobStoreError

    store = JobStore(tmp_path / "index.json")
    all_fields_stripped = {
        "id": "all-fields-stripped",
        "status": "queued",
        "example": "adapter_plate",
        "inject_break": False,
        "intake_kind": "example",
        "run_dir": str(tmp_path / "runs" / "api-all-fields-stripped"),
    }
    with pytest.raises(JobStoreError, match="missing its required"):
        store.put(all_fields_stripped["id"], all_fields_stripped)

    stripped = {
        "id": "stripped",
        "status": "queued",
        "example": "adapter_plate",
        "inject_break": False,
        "intake_kind": "example",
        "run_dir": str(tmp_path / "runs" / "api-stripped"),
        "example_contract_required": True,
    }
    with pytest.raises(JobStoreError, match="incomplete"):
        store.put(stripped["id"], stripped)

    tampered = _example_contract_record(tmp_path)
    tampered["id"] = "tampered"
    tampered["example_run_root"] = str(tmp_path / "runs" / "api-tampered")
    tampered["run_dir"] = tampered["example_run_root"]
    tampered["example_contract_digest"] = "0" * 64
    with pytest.raises(JobStoreError, match="digest"):
        store.put(tampered["id"], tampered)


def test_pre_schema_example_record_remains_readable_for_legacy_recovery(tmp_path):
    from api.jobs import JobStore

    index = tmp_path / "legacy-index.json"
    legacy = {
        "legacy-example": {
            "id": "legacy-example",
            "status": "finished",
            "seq": 1,
            "example": "adapter_plate",
            "inject_break": False,
            "intake_kind": "example",
            "run_dir": str(tmp_path / "legacy-run"),
            "worker_epoch": 0,
            "worker_owner": None,
            "worker_active": False,
        }
    }
    index.write_text(json.dumps(legacy, sort_keys=True))

    restored = JobStore(index).get("legacy-example")
    assert restored is not None
    assert "record_schema_version" not in restored
    assert restored["run_dir"] == legacy["legacy-example"]["run_dir"]


def test_api_restart_simulation(tmp_path):
    import api.main

    parent_store = api.main.STORE.path.resolve()
    parent_examples = api.main.EXAMPLES_DIR.resolve()
    runtime_root = Path(os.environ["LATTICE_TEST_RUNTIME_ROOT"]).resolve()
    assert parent_store.is_relative_to(runtime_root)
    assert parent_examples.is_relative_to(runtime_root)

    store_file = (tmp_path / "restart_index.json").resolve()
    env = os.environ.copy()
    env.update(
        {
            "LATTICE_API_SYNC": "1",
            "LATTICE_RUNS_DIR": str(store_file.parent),
            "LATTICE_RUNS_INDEX": str(store_file),
            "LATTICE_TEST_EXAMPLES_DIR": str(parent_examples),
        }
    )
    for key in ("ZAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        env.pop(key, None)

    first = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import json
import os
from pathlib import Path
from fastapi.testclient import TestClient
from api import main

main.EXAMPLES_DIR = Path(os.environ["LATTICE_TEST_EXAMPLES_DIR"]).resolve()
main._ALLOW_SYNCHRONOUS_TEST_EXECUTION = True
with TestClient(main.app) as client:
    response = client.post("/runs", json={"example": "adapter_plate"})
    response.raise_for_status()
    run_id = response.json()["run_id"]
    run = client.get(f"/runs/{run_id}")
    run.raise_for_status()
    print("LATTICE_RESULT=" + json.dumps({
        "run_id": run_id,
        "status": run.json()["status"],
    }, sort_keys=True))
""",
        ],
        cwd=Path(__file__).resolve().parents[3],
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=True,
    )
    first_payload = json.loads(
        next(
            line.removeprefix("LATTICE_RESULT=")
            for line in first.stdout.splitlines()
            if line.startswith("LATTICE_RESULT=")
        )
    )
    assert first_payload["status"] == "finished"

    second_env = {**env, "LATTICE_RESTART_RUN_ID": first_payload["run_id"]}
    second = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import json
import os
from pathlib import Path
from fastapi.testclient import TestClient
from api import main

main.EXAMPLES_DIR = Path(os.environ["LATTICE_TEST_EXAMPLES_DIR"]).resolve()
main._ALLOW_SYNCHRONOUS_TEST_EXECUTION = True
run_id = os.environ["LATTICE_RESTART_RUN_ID"]
with TestClient(main.app) as client:
    response = client.get(f"/runs/{run_id}")
    response.raise_for_status()
    print("LATTICE_RESULT=" + json.dumps(response.json(), sort_keys=True))
""",
        ],
        cwd=Path(__file__).resolve().parents[3],
        env=second_env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    second_payload = json.loads(
        next(
            line.removeprefix("LATTICE_RESULT=")
            for line in second.stdout.splitlines()
            if line.startswith("LATTICE_RESULT=")
        )
    )
    assert second_payload["status"] == "finished"

    # The restart proof lives in child interpreters. It cannot re-execute the
    # shared module object or leave later tests bound to its temporary store.
    assert api.main.STORE.path.resolve() == parent_store
    assert api.main.EXAMPLES_DIR.resolve() == parent_examples


def test_jobstore_returns_copies(tmp_path):
    from api.jobs import JobStore

    store_file = tmp_path / "index.json"
    store = JobStore(store_file)

    # Put an item
    run_data = {"id": "run1", "status": "running", "meta": {"nested": "value"}}
    store.put("run1", run_data)
    assert "seq" not in run_data

    # Mutate the original dict passed to put
    run_data["status"] = "mutated_externally"
    run_data["meta"]["nested"] = "mutated_nested"

    # Verify the stored dict is not affected
    val = store.get("run1")
    assert val["status"] == "running"
    assert val["meta"]["nested"] == "value"

    # Mutate the dict returned by get
    val["status"] = "mutated_retrieved"
    val["meta"]["nested"] = "mutated_nested_retrieved"

    # Verify the stored dict is STILL not affected
    val2 = store.get("run1")
    assert val2["status"] == "running"
    assert val2["meta"]["nested"] == "value"

    # Verify list also returns copies
    lst = store.list()
    assert len(lst) == 1
    lst[0]["status"] = "mutated_in_list"
    assert store.get("run1")["status"] == "running"


def test_jobstore_malformed_index_raises_error_and_does_not_erase(tmp_path):
    from api.jobs import JobStore, JobStoreError

    store_file = tmp_path / "malformed.json"

    # 1. Write invalid JSON
    store_file.write_text("invalid json { content", encoding="utf-8")
    with pytest.raises(JobStoreError) as excinfo:
        JobStore(store_file)
    assert "Malformed index" in str(excinfo.value)
    # Check that it did not erase the file
    assert store_file.read_text(encoding="utf-8") == "invalid json { content"

    # 2. Write valid JSON but not a dict (e.g. list)
    store_file.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(JobStoreError) as excinfo:
        JobStore(store_file)
    assert "root is not a dictionary" in str(excinfo.value)
    assert store_file.read_text(encoding="utf-8") == "[1, 2, 3]"

    # 3. Write valid JSON dict but containing non-dict items
    store_file.write_text('{"run1": "not a dict"}', encoding="utf-8")
    with pytest.raises(JobStoreError) as excinfo:
        JobStore(store_file)
    assert "value for key" in str(excinfo.value)
    assert store_file.read_text(encoding="utf-8") == '{"run1": "not a dict"}'


def test_worker_lease_fences_stale_progress_and_terminal_publish(tmp_path):
    from api.jobs import JobStore

    store = JobStore(tmp_path / "index.json")
    store.put("run1", {"id": "run1", "status": "running", "run_dir": "run1"})

    first = store.claim_worker("run1", "process-a")
    assert first.epoch == 1
    assert store.update_owned(first, checkpoint_generation="ver-0001")

    replacement = store.claim_worker("run1", "process-b")
    assert replacement.epoch == 2
    assert not store.update_owned(first, status="finished", generation="ver-stale")
    assert store.update_owned(replacement, status="finished", generation="ver-0002")

    persisted = JobStore(store.path).get("run1")
    assert persisted["generation"] == "ver-0002"
    assert persisted["worker_owner"] == "process-b"
    assert persisted["worker_epoch"] == 2
    assert persisted["worker_active"] is False


def test_recovery_claim_atomically_supersedes_old_worker_epoch(tmp_path):
    from api.jobs import JobStore

    store = JobStore(tmp_path / "index.json")
    store.put("run1", {"id": "run1", "status": "running", "run_dir": "run1"})
    stale = store.claim_worker("run1", "dead-process")

    claims = store.claim_recoverable("replacement-process")

    assert len(claims) == 1
    current = claims[0]
    assert current.run_id == "run1"
    assert current.epoch == stale.epoch + 1
    assert store.get("run1")["status"] == "recovering"
    assert not store.update_owned(stale, status="finished", generation="ver-stale")
    assert store.update_owned(current, status="finished", generation="ver-current")


def test_missing_run_directory_recovery_fails_closed_and_invalidates_owner(tmp_path):
    from api.jobs import JobStore

    store = JobStore(tmp_path / "index.json")
    store.put("run1", {"id": "run1", "status": "running"})
    stale = store.claim_worker("run1", "dead-process")

    assert store.claim_recoverable("replacement-process") == []

    failed = store.get("run1")
    assert failed["status"] == "error"
    assert failed["worker_epoch"] == stale.epoch + 1
    assert failed["worker_owner"] is None
    assert failed["worker_active"] is False
    assert not store.update_owned(stale, status="finished")


def test_worker_claim_rejects_unknown_and_terminal_runs(tmp_path):
    from api.jobs import JobStore, JobStoreError

    store = JobStore(tmp_path / "index.json")
    with pytest.raises(JobStoreError, match="unknown"):
        store.claim_worker("missing", "process")

    store.put("done", {"id": "done", "status": "finished"})
    with pytest.raises(JobStoreError, match="terminal"):
        store.claim_worker("done", "process")
