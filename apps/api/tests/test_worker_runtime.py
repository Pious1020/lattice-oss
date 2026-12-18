from __future__ import annotations

import time
import threading
from pathlib import Path

import pytest

from api.jobs import JobStore, JobStoreError
from api.workers import WorkerRuntime, raise_if_cancelled


def _wait_for_release(
    lease,
    store_path: str,
    entered_path: str,
    release_path: str,
    publish: bool,
) -> None:
    Path(entered_path).write_text("ready")
    while not Path(release_path).exists():
        time.sleep(0.01)
    if publish:
        JobStore(store_path).update_owned(lease, status="finished")


def _cooperative_wait(_lease, entered_path: str) -> None:
    Path(entered_path).write_text("ready")
    while True:
        raise_if_cancelled()
        time.sleep(0.01)


def _wait_for_path(path: Path) -> None:
    for _ in range(500):
        if path.exists():
            return
        time.sleep(0.01)
    pytest.fail(f"worker did not create {path.name}")


def _wait_for_no_active(runtime: WorkerRuntime) -> None:
    for _ in range(500):
        if not runtime.active_run_ids():
            return
        time.sleep(0.01)
    pytest.fail("worker did not exit")


def _running(store: JobStore, run_id: str = "run1") -> None:
    store.put(
        run_id,
        {"id": run_id, "status": "running", "run_dir": f"runs/{run_id}"},
    )


def test_synchronous_worker_requires_explicit_test_constructor_gate(tmp_path):
    store = JobStore(tmp_path / "index.json")
    _running(store)
    runtime = WorkerRuntime(store, owner="production-runtime")

    with pytest.raises(RuntimeError, match="disabled outside an explicit test runtime"):
        runtime.launch("run1", lambda _lease: None, synchronous=True)

    assert runtime._tracker_thread is None
    current = store.get("run1")
    assert current["worker_active"] is False
    assert current["worker_epoch"] == 0
    runtime.shutdown(deadline_s=1, cooperative_grace_s=0)


def test_shutdown_reports_noncooperative_synchronous_test_survivor(tmp_path):
    store = JobStore(tmp_path / "index.json")
    _running(store)
    runtime = WorkerRuntime(
        store,
        owner="test-runtime",
        allow_synchronous_for_tests=True,
    )
    entered = tmp_path / "entered"
    release = tmp_path / "release"
    errors: list[BaseException] = []

    def run() -> None:
        try:
            runtime.launch(
                "run1",
                _wait_for_release,
                str(store.path),
                str(entered),
                str(release),
                False,
                synchronous=True,
            )
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    _wait_for_path(entered)

    with pytest.raises(RuntimeError, match="live managed processes: run1"):
        runtime.shutdown(deadline_s=0.15, cooperative_grace_s=0)

    release.write_text("release")
    worker.join(timeout=3)
    assert not worker.is_alive()
    assert errors == []


def test_synchronous_worker_projects_only_through_its_lease(tmp_path):
    store = JobStore(tmp_path / "index.json")
    _running(store)
    runtime = WorkerRuntime(
        store, owner="process-a", allow_synchronous_for_tests=True
    )

    def finish(lease):
        assert store.update_owned(lease, status="finished", generation="ver-0001")

    lease = runtime.launch("run1", finish, synchronous=True)

    assert lease.owner == "process-a"
    assert runtime.active_run_ids() == ()
    assert store.get("run1")["generation"] == "ver-0001"
    assert store.get("run1")["worker_active"] is False


def test_worker_return_without_terminal_projection_fails_closed(tmp_path):
    store = JobStore(tmp_path / "index.json")
    _running(store)
    runtime = WorkerRuntime(
        store, owner="process-a", allow_synchronous_for_tests=True
    )

    runtime.launch("run1", lambda lease: None, synchronous=True)

    failed = store.get("run1")
    assert failed["status"] == "error"
    assert failed["worker_active"] is False
    assert failed["error"] == (
        "WorkerProtocolError: worker target returned without publishing a terminal "
        "status through its lease"
    )


def test_runtime_fences_legacy_callback_update_through_bound_lease(tmp_path):
    store = JobStore(tmp_path / "index.json")
    _running(store)
    runtime = WorkerRuntime(
        store, owner="process-a", allow_synchronous_for_tests=True
    )

    def legacy_callback(_lease):
        store.update("run1", status="finished", generation="ver-0001")

    runtime.launch("run1", legacy_callback, synchronous=True)

    completed = store.get("run1")
    assert completed["status"] == "finished"
    assert completed["generation"] == "ver-0001"
    assert completed["worker_active"] is False


def test_duplicate_live_worker_is_rejected_without_superseding_epoch(tmp_path):
    store = JobStore(tmp_path / "index.json")
    _running(store)
    runtime = WorkerRuntime(store, owner="process-a")
    entered = tmp_path / "entered"
    release = tmp_path / "release"

    first = runtime.launch(
        "run1",
        _wait_for_release,
        str(store.path),
        str(entered),
        str(release),
        True,
    )
    _wait_for_path(entered)

    with pytest.raises(JobStoreError, match="active worker"):
        runtime.launch(
            "run1",
            _wait_for_release,
            str(store.path),
            str(entered),
            str(release),
            True,
        )

    assert store.get("run1")["worker_epoch"] == first.epoch
    release.write_text("release")
    _wait_for_no_active(runtime)
    runtime.shutdown(deadline_s=1, cooperative_grace_s=0.1)


def test_returning_superseded_worker_cannot_fail_replacement_owner(tmp_path):
    store = JobStore(tmp_path / "index.json")
    _running(store)
    runtime = WorkerRuntime(store, owner="process-a")
    entered = tmp_path / "entered"
    release = tmp_path / "release"

    stale = runtime.launch(
        "run1",
        _wait_for_release,
        str(store.path),
        str(entered),
        str(release),
        False,
    )
    _wait_for_path(entered)
    replacement = store.claim_worker("run1", "process-b")
    assert replacement.epoch == stale.epoch + 1

    release.write_text("release")
    _wait_for_no_active(runtime)
    runtime.shutdown(deadline_s=1, cooperative_grace_s=0.1)

    current = store.get("run1")
    assert current["status"] == "running"
    assert current["worker_owner"] == "process-b"
    assert current["worker_active"] is True
    assert store.update_owned(replacement, status="finished")


def test_cooperative_cancellation_exits_without_waiting_for_deadline(tmp_path):
    store = JobStore(tmp_path / "index.json")
    _running(store)
    runtime = WorkerRuntime(store, owner="process-a")
    entered = tmp_path / "entered"

    runtime.launch("run1", _cooperative_wait, str(entered))
    _wait_for_path(entered)
    started = time.monotonic()
    runtime.shutdown(deadline_s=2, cooperative_grace_s=1)
    assert time.monotonic() - started < 1.5
    assert runtime.active_run_ids() == ()
    canceled = store.get("run1")
    assert canceled["status"] == "canceled"
    assert canceled["worker_active"] is False


def test_recovery_lease_must_belong_to_launching_runtime(tmp_path):
    store = JobStore(tmp_path / "index.json")
    _running(store)
    stale = store.claim_worker("run1", "dead-process")
    assert stale.epoch == 1

    replacement = WorkerRuntime(
        store,
        owner="replacement-process",
        allow_synchronous_for_tests=True,
    )
    [lease] = replacement.claim_recoverable()
    wrong = WorkerRuntime(
        store,
        owner="other-process",
        allow_synchronous_for_tests=True,
    )

    with pytest.raises(JobStoreError, match="not owned"):
        wrong.launch_claimed(lease, lambda current: None, synchronous=True)

    replacement.launch_claimed(
        lease,
        lambda current: store.update_owned(current, status="finished"),
        synchronous=True,
    )


def test_api_projection_cannot_publish_after_lease_is_superseded(
    tmp_path, monkeypatch
):
    from api import main

    store = JobStore(tmp_path / "index.json")
    _running(store)
    monkeypatch.setattr(main, "STORE", store)
    stale = store.claim_worker("run1", "process-a")
    current = store.claim_worker("run1", "process-b")

    def publish_stale():
        main._update_job("run1", status="finished", generation="ver-stale")

    with pytest.raises(main.StaleWorkerLease, match="superseded"):
        main._run_with_lease(stale, publish_stale, ())

    def publish_current():
        main._update_job("run1", status="finished", generation="ver-current")

    main._run_with_lease(current, publish_current, ())
    assert store.get("run1")["generation"] == "ver-current"
