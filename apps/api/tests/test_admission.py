"""Bounded rate, capacity, rollback, recovery-priority, and fairness tests."""

from __future__ import annotations

import threading
import time

import pytest

from api.admission import (
    AdmissionError,
    FairWorkScheduler,
    IdempotencyConflict,
    TokenBucket,
)
from api.jobs import JobStore, WorkerLease


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class ControlledRuntime:
    def __init__(self, store: JobStore) -> None:
        self.store = store
        self.launched: list[str] = []
        self.completions = {}
        self.fail_next = False
        self.shutdown_calls = 0
        self.shutdown_arguments: list[tuple[float, float]] = []

    def launch(
        self,
        run_id,
        target,
        *args,
        synchronous=False,
        on_complete=None,
    ):
        lease = self.store.claim_worker(run_id, "runtime")
        if self.fail_next:
            self.fail_next = False
            self.store.fail_worker_launch(lease, reason="spawn failed")
            raise RuntimeError("spawn failed")
        self.launched.append(run_id)
        if synchronous:
            target(lease, *args)
            return lease
        self.completions[run_id] = (lease, target, args, on_complete)
        return lease

    def finish(self, run_id: str) -> None:
        lease, target, args, on_complete = self.completions.pop(run_id)
        target(lease, *args)
        if on_complete is not None:
            on_complete(run_id)

    def cancel(self, run_id: str, *, reason: str) -> bool:
        item = self.completions.pop(run_id, None)
        if item is None:
            return False
        lease, _target, _args, on_complete = item
        self.store.update_owned(lease, status="canceled", error=reason)
        if on_complete is not None:
            on_complete(run_id)
        return True

    def shutdown(self, *, deadline_s: float, cooperative_grace_s: float) -> None:
        self.shutdown_calls += 1
        self.shutdown_arguments.append((deadline_s, cooperative_grace_s))
        for run_id in tuple(self.completions):
            self.cancel(run_id, reason="shutdown")


def _scheduler(
    tmp_path,
    *,
    max_active=1,
    max_pending=4,
    clock=None,
    global_bucket_capacity=100,
    per_client_bucket_capacity=100,
):
    store = JobStore(tmp_path / "index.json")
    runtime = ControlledRuntime(store)
    scheduler = FairWorkScheduler(
        store=store,
        runtime=runtime,
        max_active=max_active,
        max_pending=max_pending,
        global_bucket_capacity=global_bucket_capacity,
        global_bucket_refill_per_second=100,
        per_client_bucket_capacity=per_client_bucket_capacity,
        per_client_bucket_refill_per_second=100,
        clock=clock or Clock(),
    )
    return scheduler, runtime, store


def _finish_target(store: JobStore, generation: str):
    def finish(lease: WorkerLease) -> None:
        assert store.update_owned(
            lease, status="finished", generation=generation
        )

    return finish


def _wait_for(predicate) -> None:
    event = threading.Event()
    for _ in range(100):
        if predicate():
            return
        event.wait(0.01)
    pytest.fail("condition was not reached")


def test_token_bucket_returns_stable_retry_and_refills() -> None:
    clock = Clock()
    bucket = TokenBucket(capacity=2, refill_per_second=0.5, clock=clock)
    assert bucket.consume() is None
    assert bucket.consume() is None
    assert bucket.consume() == 2
    clock.now = 2
    assert bucket.consume() is None


def test_rejected_capacity_leaves_no_fake_record(tmp_path) -> None:
    scheduler, runtime, store = _scheduler(tmp_path, max_active=1, max_pending=0)
    scheduler.submit(
        run_id="one",
        client_id="client-a",
        record={"example": "test"},
        target=_finish_target(store, "one"),
    )
    _wait_for(lambda: runtime.launched == ["one"])

    with pytest.raises(AdmissionError) as caught:
        scheduler.submit(
            run_id="rejected",
            client_id="client-b",
            record={"example": "test"},
            target=_finish_target(store, "rejected"),
        )
    assert caught.value.status_code == 503
    assert caught.value.code == "capacity_exhausted"
    assert caught.value.envelope() == {
        "error": {
            "code": "capacity_exhausted",
            "message": "work capacity is temporarily exhausted",
        }
    }
    assert store.get("rejected") is None
    runtime.finish("one")
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)


def test_store_failure_rolls_back_rate_token(monkeypatch, tmp_path) -> None:
    scheduler, runtime, store = _scheduler(
        tmp_path,
        global_bucket_capacity=1,
        per_client_bucket_capacity=1,
    )
    original = store.put
    calls = 0

    def fail_once(key, value):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("disk unavailable")
        return original(key, value)

    monkeypatch.setattr(store, "put", fail_once)
    with pytest.raises(OSError):
        scheduler.submit(
            run_id="failed",
            client_id="client-a",
            record={"example": "test"},
            target=lambda _lease: None,
        )
    scheduler.submit(
        run_id="accepted",
        client_id="client-a",
        record={"example": "test"},
        target=_finish_target(store, "accepted"),
    )
    assert store.get("failed") is None
    runtime.finish("accepted")
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)


def test_post_token_store_read_failure_refunds_global_and_client_buckets(
    monkeypatch,
    tmp_path,
) -> None:
    scheduler, runtime, store = _scheduler(
        tmp_path,
        global_bucket_capacity=1,
        per_client_bucket_capacity=1,
    )
    original = store.outstanding_count
    calls = 0

    def fail_once():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("index read failed")
        return original()

    monkeypatch.setattr(store, "outstanding_count", fail_once)
    with pytest.raises(OSError, match="index read failed"):
        scheduler.submit(
            run_id="failed-read",
            client_id="client-a",
            record={"example": "test"},
            target=lambda _lease: None,
        )

    scheduler.submit(
        run_id="accepted-after-read",
        client_id="client-a",
        record={"example": "test"},
        target=_finish_target(store, "accepted-after-read"),
    )
    runtime.finish("accepted-after-read")
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)


def test_external_store_read_failure_refunds_global_and_client_buckets(
    monkeypatch,
    tmp_path,
) -> None:
    scheduler, _runtime, store = _scheduler(
        tmp_path,
        global_bucket_capacity=1,
        per_client_bucket_capacity=1,
    )
    original = store.outstanding_count
    calls = 0

    def fail_once():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("index read failed")
        return original()

    monkeypatch.setattr(store, "outstanding_count", fail_once)
    with pytest.raises(OSError, match="index read failed"):
        scheduler.reserve_external(
            reservation_id="failed-read",
            client_id="client-a",
        )

    reservation = scheduler.reserve_external(
        reservation_id="accepted-after-read",
        client_id="client-a",
    )
    assert scheduler.release_external(reservation)
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)


def test_capacity_rejection_refunds_global_and_client_buckets(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put(
        "durable",
        {
            "id": "durable",
            "status": "recovering",
            "run_dir": "durable",
        },
    )
    runtime = ControlledRuntime(store)
    scheduler = FairWorkScheduler(
        store=store,
        runtime=runtime,
        max_active=1,
        max_pending=0,
        global_bucket_capacity=1,
        global_bucket_refill_per_second=0.001,
        per_client_bucket_capacity=1,
        per_client_bucket_refill_per_second=0.001,
        clock=Clock(),
    )

    with pytest.raises(AdmissionError) as caught:
        scheduler.submit(
            run_id="capacity-rejected",
            client_id="client-a",
            record={"example": "test"},
            target=lambda _lease: None,
        )
    assert caught.value.code == "capacity_exhausted"
    store.admin_update(
        "durable",
        reason="test releases durable capacity",
        status="error",
        error="released",
    )

    scheduler.submit(
        run_id="accepted-after-capacity",
        client_id="client-a",
        record={"example": "test"},
        target=_finish_target(store, "accepted-after-capacity"),
    )
    runtime.finish("accepted-after-capacity")
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)


def test_external_capacity_rejection_refunds_global_and_client_buckets(
    tmp_path,
) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put(
        "durable",
        {
            "id": "durable",
            "status": "recovering",
            "run_dir": "durable",
        },
    )
    runtime = ControlledRuntime(store)
    scheduler = FairWorkScheduler(
        store=store,
        runtime=runtime,
        max_active=1,
        max_pending=0,
        global_bucket_capacity=1,
        global_bucket_refill_per_second=0.001,
        per_client_bucket_capacity=1,
        per_client_bucket_refill_per_second=0.001,
        clock=Clock(),
    )

    with pytest.raises(AdmissionError) as caught:
        scheduler.reserve_external(
            reservation_id="capacity-rejected",
            client_id="client-a",
        )
    assert caught.value.code == "capacity_exhausted"
    store.admin_update(
        "durable",
        reason="test releases durable capacity",
        status="error",
        error="released",
    )

    reservation = scheduler.reserve_external(
        reservation_id="accepted-after-capacity",
        client_id="client-a",
    )
    assert scheduler.release_external(reservation)
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)


def test_launch_failure_becomes_terminal_not_fake_running(tmp_path) -> None:
    scheduler, runtime, store = _scheduler(tmp_path)
    runtime.fail_next = True
    scheduler.submit(
        run_id="launch-fails",
        client_id="client-a",
        record={"example": "test"},
        target=lambda _lease: None,
    )
    _wait_for(lambda: store.get("launch-fails")["status"] == "error")
    assert store.get("launch-fails")["worker_active"] is False
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)


def test_blocked_store_read_does_not_hold_lifecycle_condition(
    monkeypatch,
    tmp_path,
) -> None:
    scheduler, runtime, store = _scheduler(tmp_path)
    entered = threading.Event()
    release = threading.Event()
    original = store.outstanding_count
    failures: list[BaseException] = []

    def blocked_count():
        entered.set()
        assert release.wait(timeout=2)
        return original()

    def submit() -> None:
        try:
            scheduler.submit(
                run_id="blocked",
                client_id="client-a",
                record={"example": "test"},
                target=lambda _lease: None,
            )
        except BaseException as exc:
            failures.append(exc)

    monkeypatch.setattr(store, "outstanding_count", blocked_count)
    thread = threading.Thread(target=submit)
    thread.start()
    assert entered.wait(timeout=1)

    started = time.monotonic()
    assert scheduler.snapshot()["active_count"] == 0
    scheduler.shutdown(deadline_s=0.15, cooperative_grace_s=0)
    assert time.monotonic() - started < 0.3
    assert runtime.shutdown_calls == 1

    release.set()
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert len(failures) == 1
    assert isinstance(failures[0], AdmissionError)
    assert failures[0].code == "service_unavailable"
    assert store.get("blocked") is None


def test_blocked_queued_cancel_does_not_hold_lifecycle_condition(
    monkeypatch,
    tmp_path,
) -> None:
    scheduler, runtime, store = _scheduler(tmp_path, max_pending=2)
    scheduler.submit(
        run_id="active",
        client_id="client-a",
        record={"example": "test"},
        target=_finish_target(store, "active"),
    )
    scheduler.submit(
        run_id="queued",
        client_id="client-b",
        record={"example": "test"},
        target=_finish_target(store, "queued"),
    )
    _wait_for(lambda: runtime.launched == ["active"])
    entered = threading.Event()
    release = threading.Event()
    original = store.cancel_queued
    outcomes: list[bool] = []

    def blocked_cancel(run_id, *, reason):
        entered.set()
        assert release.wait(timeout=2)
        return original(run_id, reason=reason)

    monkeypatch.setattr(store, "cancel_queued", blocked_cancel)
    thread = threading.Thread(
        target=lambda: outcomes.append(
            scheduler.cancel("queued", reason="client canceled")
        )
    )
    thread.start()
    assert entered.wait(timeout=1)

    assert scheduler.snapshot()["pending_count"] == 0
    scheduler.shutdown(deadline_s=0.2, cooperative_grace_s=0)
    assert runtime.shutdown_calls == 1

    release.set()
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert outcomes == [False]
    assert store.get("queued")["status"] == "canceled"


def test_round_robin_fairness_and_recovery_priority(tmp_path) -> None:
    scheduler, runtime, store = _scheduler(tmp_path, max_pending=8)
    for run_id, client_id in (
        ("a1", "a"),
        ("a2", "a"),
        ("b1", "b"),
        ("b2", "b"),
    ):
        scheduler.submit(
            run_id=run_id,
            client_id=client_id,
            record={"example": "test"},
            target=_finish_target(store, run_id),
        )
    _wait_for(lambda: len(runtime.launched) == 1)
    store.put(
        "recover",
        {"id": "recover", "status": "recovering", "run_dir": "recover"},
    )
    scheduler.enqueue_recovery(
        run_id="recover", target=_finish_target(store, "recover")
    )

    for expected_count in range(2, 6):
        runtime.finish(runtime.launched[-1])
        _wait_for(lambda: len(runtime.launched) == expected_count)
    runtime.finish(runtime.launched[-1])

    assert runtime.launched[1] == "recover"
    assert runtime.launched[2:] == ["a2", "b1", "b2"] or runtime.launched[2:] == [
        "b1",
        "a2",
        "b2",
    ]
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)


def test_durable_recovery_drains_through_active_cap_without_pending_queue(tmp_path) -> None:
    scheduler, runtime, store = _scheduler(tmp_path, max_active=2, max_pending=0)
    run_ids = [f"recover-{index}" for index in range(5)]
    for run_id in run_ids:
        store.put(
            run_id,
            {"id": run_id, "status": "recovering", "run_dir": run_id},
        )

    scheduler.start_recovery(
        run_ids=run_ids,
        target=lambda lease, run_id: store.update_owned(
            lease, status="finished", generation=run_id
        ),
        args_for_run=lambda run_id: (run_id,),
    )

    _wait_for(lambda: len(runtime.launched) == 2)
    assert scheduler.snapshot()["active_count"] == 2
    assert scheduler.snapshot()["pending_count"] == 0
    while runtime.completions:
        runtime.finish(next(iter(runtime.completions)))
        assert scheduler.snapshot()["active_count"] <= 2
        assert scheduler.snapshot()["pending_count"] == 0

    assert runtime.launched == run_ids
    assert all(store.get(run_id)["status"] == "finished" for run_id in run_ids)
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)


def test_recovery_weight_guarantees_progress_and_bounds_normal_wait(tmp_path) -> None:
    scheduler, runtime, store = _scheduler(tmp_path, max_active=1, max_pending=8)
    for run_id, client_id in (
        ("normal-0", "a"),
        ("normal-1", "a"),
        ("normal-2", "b"),
    ):
        scheduler.submit(
            run_id=run_id,
            client_id=client_id,
            record={"example": "test"},
            target=_finish_target(store, run_id),
        )
    _wait_for(lambda: runtime.launched == ["normal-0"])

    recovery_ids = [f"recover-{index}" for index in range(6)]
    for run_id in recovery_ids:
        store.put(
            run_id,
            {"id": run_id, "status": "recovering", "run_dir": run_id},
        )
    scheduler.start_recovery(
        run_ids=recovery_ids,
        target=lambda lease, run_id: store.update_owned(
            lease,
            status="finished",
            generation=run_id,
        ),
        args_for_run=lambda run_id: (run_id,),
    )

    runtime.finish("normal-0")
    assert runtime.launched[-1] == "recover-0"
    runtime.finish("recover-0")
    assert runtime.launched[-1] == "recover-1"
    runtime.finish("recover-1")
    _wait_for(lambda: len(runtime.launched) == 4)
    assert runtime.launched[:4] == [
        "normal-0",
        "recover-0",
        "recover-1",
        "normal-1",
    ]

    runtime.finish("normal-1")
    assert runtime.launched[-1] == "recover-2"
    runtime.finish("recover-2")
    assert runtime.launched[-1] == "recover-3"
    runtime.finish("recover-3")
    _wait_for(lambda: len(runtime.launched) == 7)
    assert runtime.launched[-1] == "normal-2"
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)


def test_request_id_repeats_without_duplicate_record(tmp_path) -> None:
    scheduler, _runtime, store = _scheduler(tmp_path)
    first = scheduler.submit(
        run_id="one",
        client_id="client-a",
        request_id="request-1",
        request_fingerprint="a" * 64,
        record={"example": "test"},
        target=_finish_target(store, "one"),
    )
    repeated = scheduler.submit(
        run_id="two",
        client_id="client-a",
        request_id="request-1",
        request_fingerprint="a" * 64,
        record={"example": "test"},
        target=_finish_target(store, "two"),
    )
    assert first.repeated is False
    assert repeated == type(first)(run_id="one", repeated=True)
    assert store.get("two") is None
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)


def test_request_id_survives_scheduler_restart_and_rejects_conflict(tmp_path) -> None:
    scheduler, _runtime, store = _scheduler(tmp_path)
    scheduler.submit(
        run_id="original",
        client_id="client-a",
        request_id="request-durable",
        request_fingerprint="b" * 64,
        record={"example": "test"},
        target=_finish_target(store, "original"),
    )
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)

    runtime = ControlledRuntime(store)
    restarted = FairWorkScheduler(
        store=store,
        runtime=runtime,
        max_active=1,
        max_pending=1,
        global_bucket_capacity=100,
        global_bucket_refill_per_second=100,
        per_client_bucket_capacity=100,
        per_client_bucket_refill_per_second=100,
        clock=Clock(),
    )
    replay = restarted.submit(
        run_id="duplicate",
        client_id="client-a",
        request_id="request-durable",
        request_fingerprint="b" * 64,
        record={"example": "test"},
        target=_finish_target(store, "duplicate"),
    )
    assert replay == type(replay)(run_id="original", repeated=True)
    assert store.get("duplicate") is None

    with pytest.raises(IdempotencyConflict):
        restarted.submit(
            run_id="conflict",
            client_id="client-a",
            request_id="request-durable",
            request_fingerprint="c" * 64,
            record={"example": "test"},
            target=_finish_target(store, "conflict"),
        )
    assert store.get("conflict") is None
    restarted.shutdown(deadline_s=1, cooperative_grace_s=0)


def test_shutdown_cancels_queued_and_is_repeatable(tmp_path) -> None:
    scheduler, runtime, store = _scheduler(tmp_path, max_pending=2)
    scheduler.submit(
        run_id="active",
        client_id="client-a",
        record={"example": "test"},
        target=_finish_target(store, "active"),
    )
    scheduler.submit(
        run_id="queued",
        client_id="client-b",
        record={"example": "test"},
        target=_finish_target(store, "queued"),
    )
    _wait_for(lambda: runtime.launched == ["active"])
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)
    assert store.get("queued")["status"] == "canceled"
    assert store.get("active")["status"] == "canceled"
    assert runtime.shutdown_calls == 2


def test_shutdown_reports_live_dispatcher_after_worker_shutdown(
    monkeypatch,
    tmp_path,
) -> None:
    scheduler, runtime, _store = _scheduler(tmp_path)

    with monkeypatch.context() as scoped:
        scoped.setattr(scheduler._dispatcher, "join", lambda timeout: None)
        scoped.setattr(scheduler._dispatcher, "is_alive", lambda: True)
        with pytest.raises(RuntimeError, match="scheduler shutdown could not complete"):
            scheduler.shutdown(deadline_s=0.2, cooperative_grace_s=0)

    assert runtime.shutdown_calls == 1
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)
    assert runtime.shutdown_calls == 2


def test_shutdown_reserves_worker_deadline_when_queued_store_transition_wedges(
    monkeypatch,
    tmp_path,
) -> None:
    scheduler, runtime, store = _scheduler(tmp_path, max_pending=2)
    scheduler.submit(
        run_id="active",
        client_id="client-a",
        record={"example": "test"},
        target=_finish_target(store, "active"),
    )
    scheduler.submit(
        run_id="queued-a",
        client_id="client-b",
        record={"example": "test"},
        target=_finish_target(store, "queued-a"),
    )
    scheduler.submit(
        run_id="queued-b",
        client_id="client-c",
        record={"example": "test"},
        target=_finish_target(store, "queued-b"),
    )
    _wait_for(lambda: runtime.launched == ["active"])
    entered = threading.Event()
    release = threading.Event()
    original = store.cancel_all_queued

    def blocked_cancel_all(*, reason):
        entered.set()
        assert release.wait(timeout=2)
        return original(reason=reason)

    monkeypatch.setattr(store, "cancel_all_queued", blocked_cancel_all)
    monkeypatch.setattr(
        store,
        "cancel_queued",
        lambda *_args, **_kwargs: pytest.fail(
            "shutdown must not serialize cancellation by run ID"
        ),
    )

    started = time.monotonic()
    with pytest.raises(RuntimeError, match="scheduler shutdown could not complete"):
        scheduler.shutdown(deadline_s=0.12, cooperative_grace_s=0.1)
    elapsed = time.monotonic() - started

    assert entered.is_set()
    assert elapsed < 0.2
    assert runtime.shutdown_calls == 1
    runtime_deadline, runtime_grace = runtime.shutdown_arguments[0]
    assert 0.05 <= runtime_deadline <= 0.12
    assert runtime_grace <= runtime_deadline
    release.set()
    _wait_for(
        lambda: all(
            store.get(run_id)["status"] == "canceled"
            for run_id in ("queued-a", "queued-b")
        )
    )
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)
    assert runtime.shutdown_calls == 2
    assert all(
        store.get(run_id)["status"] == "canceled"
        for run_id in ("active", "queued-a", "queued-b")
    )


def test_external_coordinator_reservation_shares_active_and_rate_capacity(tmp_path) -> None:
    scheduler, _runtime, _store = _scheduler(tmp_path, max_active=1, max_pending=1)
    reservation = scheduler.reserve_external(
        reservation_id="turn-1", client_id="workspace-a"
    )
    assert scheduler.snapshot()["active_count"] == 1

    with pytest.raises(AdmissionError) as caught:
        scheduler.reserve_external(
            reservation_id="turn-2", client_id="workspace-b"
        )
    assert caught.value.code == "capacity_exhausted"
    assert scheduler.release_external(reservation)
    assert not scheduler.release_external(reservation)
    scheduler.reserve_external(reservation_id="turn-2", client_id="workspace-b")
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)
    assert scheduler.snapshot()["active_count"] == 0


def test_external_prelaunch_rollback_refunds_rate_token(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    runtime = ControlledRuntime(store)
    scheduler = FairWorkScheduler(
        store=store,
        runtime=runtime,
        max_active=1,
        max_pending=1,
        global_bucket_capacity=1,
        global_bucket_refill_per_second=0.001,
        per_client_bucket_capacity=1,
        per_client_bucket_refill_per_second=0.001,
        clock=Clock(),
    )
    first = scheduler.reserve_external(reservation_id="first", client_id="client")
    assert scheduler.release_external(first, refund_rate=True)
    second = scheduler.reserve_external(reservation_id="second", client_id="client")
    assert scheduler.release_external(second)
    with pytest.raises(AdmissionError) as caught:
        scheduler.reserve_external(reservation_id="third", client_id="client")
    assert caught.value.code == "rate_limited"
    scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)


@pytest.mark.parametrize("unsafe_id", [" run", "run ", "run\nname", "x" * 257])
def test_recovery_rejects_noncanonical_ids_instead_of_normalizing(
    tmp_path,
    unsafe_id,
) -> None:
    scheduler, _runtime, _store = _scheduler(tmp_path)
    try:
        with pytest.raises(ValueError, match="canonical printable"):
            scheduler.start_recovery(
                run_ids=[unsafe_id],
                target=lambda *_args: None,
                args_for_run=lambda _run_id: (),
            )
        assert scheduler.snapshot()["recovery_source_active"] is False
    finally:
        scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)


def test_recovery_source_failure_does_not_poison_later_recovery(tmp_path) -> None:
    scheduler, runtime, store = _scheduler(tmp_path)
    try:
        with pytest.raises(RuntimeError, match="argument factory failed"):
            scheduler.start_recovery(
                run_ids=["failed-source"],
                target=lambda *_args: None,
                args_for_run=lambda _run_id: (_ for _ in ()).throw(
                    RuntimeError("argument factory failed")
                ),
            )
        assert scheduler.snapshot()["recovery_source_active"] is False

        store.put(
            "healthy-source",
            {
                "id": "healthy-source",
                "status": "recovering",
                "run_dir": "healthy-source",
            },
        )
        scheduler.start_recovery(
            run_ids=["healthy-source"],
            target=lambda *_args: None,
            args_for_run=lambda run_id: (run_id,),
        )
        _wait_for(lambda: runtime.launched == ["healthy-source"])
    finally:
        scheduler.shutdown(deadline_s=1, cooperative_grace_s=0)
