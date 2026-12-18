"""Bounded cross-process JobStore and durable worker-fence contracts."""

from __future__ import annotations

import json
import multiprocessing

import pytest

from api.jobs import (
    ACTIVE_STATUSES,
    JOB_STATUSES,
    OUTSTANDING_STATUSES,
    PENDING_STATUSES,
    RECOVERABLE_STATUSES,
    TERMINAL_STATUSES,
    JobStore,
    JobStoreError,
)


def _put_after_gate(path: str, key: str, gate) -> None:
    store = JobStore(path)
    gate.wait(timeout=10)
    store.put(key, {"id": key, "status": "finished"})


def _conditional_update_after_gate(
    path: str,
    gate,
    results,
    contender: str,
) -> None:
    store = JobStore(path)
    gate.wait(timeout=10)
    results.put(
        store.admin_update_if(
            "run",
            reason="select exactly one projection writer",
            expected={"projection_revision": None},
            projection_revision=1,
            projection_writer=contender,
        )
    )


def test_status_taxonomy_is_defined_once_and_disjoint() -> None:
    assert TERMINAL_STATUSES.isdisjoint(OUTSTANDING_STATUSES)
    assert PENDING_STATUSES.isdisjoint(ACTIVE_STATUSES)
    assert RECOVERABLE_STATUSES == ACTIVE_STATUSES
    assert JOB_STATUSES == TERMINAL_STATUSES | OUTSTANDING_STATUSES


def test_index_and_record_bounds_fail_closed_without_replacing_input(tmp_path) -> None:
    path = tmp_path / "index.json"
    oversized = b"x" * 257
    path.write_bytes(oversized)
    with pytest.raises(JobStoreError, match="exceeds 256 byte"):
        JobStore(
            path,
            max_index_bytes=256,
            max_record_bytes=128,
            max_string_bytes=64,
        )
    assert path.read_bytes() == oversized

    path.write_text(
        json.dumps(
            {
                "run": {
                    "id": "run",
                    "seq": 1,
                    "status": "finished",
                    "nested": {"one": {"two": {"three": True}}},
                }
            }
        )
    )
    with pytest.raises(JobStoreError, match="exceeds depth"):
        JobStore(path, max_record_depth=2)


def test_put_rejects_bad_shape_and_preserves_prior_generation(tmp_path) -> None:
    store = JobStore(
        tmp_path / "index.json",
        max_records=2,
        max_record_bytes=512,
        max_string_bytes=32,
    )
    store.put("one", {"id": "one", "status": "finished"})

    with pytest.raises(JobStoreError, match="id does not match"):
        store.put("two", {"id": "wrong", "status": "finished"})
    with pytest.raises(JobStoreError, match="invalid status"):
        store.put("two", {"id": "two", "status": "pretending"})
    with pytest.raises(JobStoreError, match="string larger"):
        store.put(
            "two",
            {"id": "two", "status": "finished", "error": "x" * 33},
        )

    assert store.get("one")["status"] == "finished"
    assert store.get("two") is None


@pytest.mark.parametrize("limit", [True, -1, 1_001, 1.5, "10"])
def test_list_rejects_boolean_negative_and_absurd_limits(tmp_path, limit) -> None:
    store = JobStore(tmp_path / "index.json")
    with pytest.raises(JobStoreError, match="limit must be an integer"):
        store.list(limit=limit)


def test_list_rejects_unknown_status_and_accepts_zero_limit(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put("one", {"id": "one", "status": "finished"})
    with pytest.raises(JobStoreError, match="invalid status filter"):
        store.list(status="done")
    assert store.list(limit=0) == []


def test_concurrent_process_mutations_reload_under_flock(tmp_path) -> None:
    path = tmp_path / "index.json"
    JobStore(path)
    context = multiprocessing.get_context("spawn")
    gate = context.Event()
    processes = [
        context.Process(target=_put_after_gate, args=(str(path), f"run-{index}", gate))
        for index in range(8)
    ]
    for process in processes:
        process.start()
    gate.set()
    for process in processes:
        process.join(timeout=20)
        assert process.exitcode == 0

    reloaded = JobStore(path)
    assert {record["id"] for record in reloaded.list(limit=20)} == {
        f"run-{index}" for index in range(8)
    }
    assert sorted(record["seq"] for record in reloaded.list(limit=20)) == list(
        range(1, 9)
    )


def test_conditional_admin_update_is_a_cross_process_compare_and_swap(
    tmp_path,
) -> None:
    path = tmp_path / "index.json"
    store = JobStore(path)
    store.put("run", {"id": "run", "status": "finished"})
    context = multiprocessing.get_context("spawn")
    gate = context.Event()
    results = context.Queue()
    processes = [
        context.Process(
            target=_conditional_update_after_gate,
            args=(str(path), gate, results, contender),
        )
        for contender in ("one", "two")
    ]
    for process in processes:
        process.start()
    gate.set()
    for process in processes:
        process.join(timeout=20)
        assert process.exitcode == 0

    assert sorted(results.get(timeout=5) for _ in processes) == [False, True]
    projected = JobStore(path).get("run")
    assert projected is not None
    assert projected["projection_revision"] == 1
    assert projected["projection_writer"] in {"one", "two"}


def test_conditional_admin_update_rejects_invalid_or_protected_mutations(
    tmp_path,
) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put("run", {"id": "run", "status": "finished"})

    with pytest.raises(JobStoreError, match="expected fields"):
        store.admin_update_if(
            "run",
            reason="missing condition",
            expected={},
            value=True,
        )
    with pytest.raises(JobStoreError, match="protected fields"):
        store.admin_update_if(
            "run",
            reason="must not replace identity",
            expected={"status": "finished"},
            id="other",
        )
    assert not store.admin_update_if(
        "run",
        reason="stale compare",
        expected={"status": "queued"},
        value=True,
    )
    assert "value" not in store.get("run")


def test_shutdown_fence_invalidates_epoch_before_stale_publication(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put(
        "run",
        {"id": "run", "status": "queued", "run_dir": str(tmp_path / "run")},
    )
    lease = store.claim_worker("run", "api-one")

    assert store.fence_worker_for_shutdown(lease, reason="shutdown deadline expired")
    fenced = store.get("run")
    assert fenced["status"] == "recovering"
    assert fenced["worker_epoch"] == lease.epoch + 1
    assert fenced["worker_owner"] is None
    assert fenced["worker_active"] is False
    assert not store.update_owned(lease, status="finished", generation="stale")


def test_duplicate_put_cannot_reset_epoch_or_revalidate_a_stale_lease(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put("run", {"id": "run", "status": "queued"})
    original_lease = store.claim_worker("run", "api-owner")

    with pytest.raises(JobStoreError, match="already exists"):
        store.put("run", {"id": "run", "status": "queued"})

    assert store.fence_worker_for_shutdown(
        original_lease,
        reason="test fences the original worker",
    )
    fenced = store.get("run")
    assert fenced["worker_epoch"] == original_lease.epoch + 1
    assert not store.update_owned(original_lease, status="finished")


def test_outstanding_accounting_survives_reload_and_queue_cancel(tmp_path) -> None:
    path = tmp_path / "index.json"
    store = JobStore(path)
    store.put("queued", {"id": "queued", "status": "queued"})
    store.put("done", {"id": "done", "status": "finished"})
    assert JobStore(path).outstanding_ids() == ("queued",)
    assert JobStore(path).outstanding_count() == 1
    assert store.cancel_queued("queued", reason="API shutdown canceled queued work")
    assert JobStore(path).outstanding_count() == 0
    assert store.get("queued")["status"] == "canceled"


@pytest.mark.parametrize("unsafe_id", [" run", "run ", "run\nname", "x" * 257])
def test_job_ids_must_be_canonical_in_memory_and_on_disk(
    tmp_path,
    unsafe_id,
) -> None:
    path = tmp_path / "index.json"
    store = JobStore(path)

    with pytest.raises(JobStoreError, match="canonical"):
        store.put(unsafe_id, {"id": unsafe_id, "status": "finished"})

    path.write_text(
        json.dumps(
            {
                unsafe_id: {
                    "id": unsafe_id,
                    "seq": 1,
                    "status": "recovering",
                    "worker_active": False,
                    "worker_epoch": 0,
                    "worker_owner": None,
                }
            }
        )
    )
    with pytest.raises(JobStoreError, match="invalid record key"):
        JobStore(path)
