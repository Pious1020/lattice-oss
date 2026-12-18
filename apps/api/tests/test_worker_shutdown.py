"""Finite managed-process shutdown, launch-race, and process-tree proofs."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from api.jobs import JobStore
from api.workers import WorkerRuntime


def _noncooperative_tree(
    _lease,
    entered_path: str,
    grandchild_pid_path: str,
) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    program = (
        "import os,signal,sys,time;"
        "from pathlib import Path;"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        "Path(sys.argv[1]).write_text(str(os.getpid()));"
        "time.sleep(3600)"
    )
    subprocess.Popen(
        [sys.executable, "-c", program, grandchild_pid_path],
        close_fds=True,
    )
    Path(entered_path).write_text("ready")
    while True:
        time.sleep(60)


def _noncooperative_setsid_tree(
    _lease,
    entered_path: str,
    escaped_pid_path: str,
) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    program = (
        "import os,signal,sys,time;"
        "from pathlib import Path;"
        "os.setsid();"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        "Path(sys.argv[1]).write_text(str(os.getpid()));"
        "time.sleep(3600)"
    )
    subprocess.Popen(
        [sys.executable, "-c", program, escaped_pid_path],
        close_fds=True,
    )
    Path(entered_path).write_text("ready")
    while True:
        time.sleep(60)


def _rapid_fork_setsid_fork(_lease, escaped_pid_path: str) -> None:
    """Escape via fork/setsid/fork before the periodic tracker can run."""

    first = os.fork()
    if first == 0:
        os.setsid()
        second = os.fork()
        if second == 0:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            Path(escaped_pid_path).write_text(str(os.getpid()))
            while True:
                time.sleep(60)
        os._exit(0)
    os.waitpid(first, 0)
    while True:
        time.sleep(60)


def _finish(lease, store_path: str) -> None:
    JobStore(store_path).update_owned(lease, status="finished", generation="restart")


def _finish_after_spawning_orphan(
    lease,
    store_path: str,
    grandchild_pid_path: str,
) -> None:
    program = (
        "import os,signal,sys,time;"
        "from pathlib import Path;"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        "Path(sys.argv[1]).write_text(str(os.getpid()));"
        "time.sleep(3600)"
    )
    subprocess.Popen(
        [sys.executable, "-c", program, grandchild_pid_path],
        close_fds=True,
    )
    _wait_for_path(Path(grandchild_pid_path))
    JobStore(store_path).update_owned(
        lease,
        status="finished",
        generation="orphan-parent-finished",
    )


def _exit_after_spawning_orphan(
    _lease,
    grandchild_pid_path: str,
) -> None:
    program = (
        "import os,signal,sys,time;"
        "from pathlib import Path;"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        "Path(sys.argv[1]).write_text(str(os.getpid()));"
        "time.sleep(3600)"
    )
    subprocess.Popen(
        [sys.executable, "-c", program, grandchild_pid_path],
        close_fds=True,
    )
    _wait_for_path(Path(grandchild_pid_path))
    os._exit(0)


def _exit_without_projection(_lease) -> None:
    os._exit(0)


def _start_lock_holder(lock_path: Path, entered: Path, release: Path):
    program = (
        "import fcntl,os,sys,time;"
        "from pathlib import Path;"
        "fd=os.open(sys.argv[1],os.O_CREAT|os.O_RDWR,0o600);"
        "fcntl.flock(fd,fcntl.LOCK_EX);"
        "Path(sys.argv[2]).write_text('locked');"
        "release=Path(sys.argv[3]);"
        "\nwhile not release.exists(): time.sleep(0.01);"
        "\nfcntl.flock(fd,fcntl.LOCK_UN);os.close(fd)"
    )
    return subprocess.Popen(
        [sys.executable, "-c", program, str(lock_path), str(entered), str(release)],
        close_fds=True,
    )


def _wait_for_path(path: Path) -> None:
    for _ in range(500):
        if path.exists():
            return
        time.sleep(0.01)
    pytest.fail(f"timed out waiting for {path.name}")


def _process_is_gone_or_zombie(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    result = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)],
        check=False,
        capture_output=True,
        text=True,
        timeout=2,
    )
    state = result.stdout.strip()
    return not state or state.startswith("Z")


def _wait_for_tracked_pid(runtime: WorkerRuntime, run_id: str, pid: int) -> None:
    for _ in range(500):
        worker = runtime._workers.get(run_id)
        if worker is None:
            break
        with worker.ownership_lock:
            if pid in worker.owned_pids:
                return
        time.sleep(0.01)
    pytest.fail("descendant tracker did not record the escaped process")


@pytest.mark.skipif(os.name != "posix", reason="process groups require POSIX")
def test_noncooperative_worker_tree_is_fenced_killed_and_restartable(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put(
        "run",
        {"id": "run", "status": "running", "run_dir": str(tmp_path / "run")},
    )
    runtime = WorkerRuntime(store, owner="first-runtime")
    entered = tmp_path / "entered"
    grandchild_pid_path = tmp_path / "grandchild.pid"
    lease = runtime.launch(
        "run",
        _noncooperative_tree,
        str(entered),
        str(grandchild_pid_path),
    )
    _wait_for_path(entered)
    _wait_for_path(grandchild_pid_path)
    grandchild_pid = int(grandchild_pid_path.read_text())

    started = time.monotonic()
    runtime.shutdown(deadline_s=1.0, cooperative_grace_s=0.1)
    assert time.monotonic() - started < 1.5

    fenced = store.get("run")
    assert fenced["status"] == "recovering"
    assert fenced["worker_epoch"] == lease.epoch + 1
    assert fenced["worker_active"] is False
    assert not store.update_owned(lease, status="finished", generation="stale")
    for _ in range(200):
        if _process_is_gone_or_zombie(grandchild_pid):
            break
        time.sleep(0.01)
    assert _process_is_gone_or_zombie(grandchild_pid)

    replacement = WorkerRuntime(
        store, owner="replacement", allow_synchronous_for_tests=True
    )
    [recovery] = replacement.claim_recoverable()
    replacement.launch_claimed(
        recovery,
        _finish,
        str(store.path),
        synchronous=True,
    )
    assert store.get("run")["generation"] == "restart"
    replacement.shutdown(deadline_s=1, cooperative_grace_s=0)


@pytest.mark.skipif(os.name != "posix", reason="process groups require POSIX")
def test_monitor_kills_orphan_group_after_clean_leader_exit(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put(
        "run",
        {"id": "run", "status": "running", "run_dir": str(tmp_path / "run")},
    )
    runtime = WorkerRuntime(store, owner="runtime")
    grandchild_pid_path = tmp_path / "orphan.pid"

    runtime.launch(
        "run",
        _finish_after_spawning_orphan,
        str(store.path),
        str(grandchild_pid_path),
    )
    _wait_for_path(grandchild_pid_path)
    grandchild_pid = int(grandchild_pid_path.read_text())
    for _ in range(500):
        if not runtime.active_run_ids():
            break
        time.sleep(0.01)
    remaining_worker = runtime._workers.get("run")
    assert runtime.active_run_ids() == (), (
        remaining_worker.state if remaining_worker is not None else None,
        remaining_worker.discovery_error if remaining_worker is not None else None,
        remaining_worker.signal_error if remaining_worker is not None else None,
        (
            remaining_worker.signal_error.__cause__
            if remaining_worker is not None and remaining_worker.signal_error is not None
            else None
        ),
        remaining_worker.owned_pids if remaining_worker is not None else None,
    )
    for _ in range(200):
        if _process_is_gone_or_zombie(grandchild_pid):
            break
        time.sleep(0.01)
    assert _process_is_gone_or_zombie(grandchild_pid)
    assert store.get("run")["generation"] == "orphan-parent-finished"
    runtime.shutdown(deadline_s=1, cooperative_grace_s=0)


@pytest.mark.skipif(os.name != "posix", reason="process groups require POSIX")
def test_shutdown_tracks_and_kills_descendant_that_creates_a_new_session(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put(
        "run",
        {"id": "run", "status": "running", "run_dir": str(tmp_path / "run")},
    )
    runtime = WorkerRuntime(store, owner="runtime")
    entered = tmp_path / "entered"
    escaped_pid_path = tmp_path / "escaped.pid"
    runtime.launch(
        "run",
        _noncooperative_setsid_tree,
        str(entered),
        str(escaped_pid_path),
    )
    _wait_for_path(entered)
    _wait_for_path(escaped_pid_path)
    escaped_pid = int(escaped_pid_path.read_text())
    _wait_for_tracked_pid(runtime, "run", escaped_pid)

    runtime.shutdown(deadline_s=1, cooperative_grace_s=0)

    assert runtime.active_run_ids() == ()
    assert _process_is_gone_or_zombie(escaped_pid)


@pytest.mark.skipif(os.name != "posix", reason="process groups require POSIX")
def test_registration_drain_kills_rapid_double_fork_without_tracker(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put(
        "run",
        {"id": "run", "status": "running", "run_dir": str(tmp_path / "run")},
    )
    runtime = WorkerRuntime(store, owner="runtime")
    # Keep the periodic ps tracker stalled; shutdown must synchronously drain
    # the supported-runtime registration channel before signaling.
    runtime._descendant_tracker_loop = lambda: runtime._tracker_stop.wait(30)
    escaped_pid_path = tmp_path / "rapid-escaped.pid"
    runtime.launch("run", _rapid_fork_setsid_fork, str(escaped_pid_path))
    _wait_for_path(escaped_pid_path)
    escaped_pid = int(escaped_pid_path.read_text())

    runtime.shutdown(deadline_s=1, cooperative_grace_s=0)
    assert runtime.active_run_ids() == ()
    assert _process_is_gone_or_zombie(escaped_pid)


@pytest.mark.skipif(os.name != "posix", reason="process groups require POSIX")
def test_signal_filter_rejects_reused_pid_and_process_group(
    tmp_path, monkeypatch
) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put(
        "run",
        {"id": "run", "status": "running", "run_dir": str(tmp_path / "run")},
    )
    runtime = WorkerRuntime(store, owner="runtime")
    entered = tmp_path / "entered"
    grandchild_pid_path = tmp_path / "grandchild.pid"
    runtime.launch(
        "run",
        _noncooperative_tree,
        str(entered),
        str(grandchild_pid_path),
    )
    _wait_for_path(entered)
    worker = runtime._workers["run"]
    try:
        snapshot = runtime._discover_owned_descendants(
            worker,
            timeout_s=0.2,
            force=True,
        )
        pid = worker.process.pid
        assert pid is not None
        actual = snapshot[pid]
        reused = type(actual)(
            ppid=actual.ppid,
            pgid=actual.pgid,
            state=actual.state,
            started=f"{actual.started} reused",
        )
        signaled: list[tuple[str, int]] = []
        with monkeypatch.context() as scoped:
            scoped.setattr(os, "kill", lambda target, _sig: signaled.append(("pid", target)))
            scoped.setattr(
                os,
                "killpg",
                lambda target, _sig: signaled.append(("pgid", target)),
            )
            runtime._signal_process_tree(
                worker,
                signal.SIGKILL,
                snapshot={pid: reused},
            )
        assert signaled == []
    finally:
        runtime.shutdown(deadline_s=1, cooperative_grace_s=0)


@pytest.mark.skipif(os.name != "posix", reason="process groups require POSIX")
def test_readiness_ack_records_group_before_leader_exits(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put(
        "run",
        {"id": "run", "status": "running", "run_dir": str(tmp_path / "run")},
    )
    runtime = WorkerRuntime(store, owner="runtime")
    grandchild_pid_path = tmp_path / "readiness-orphan.pid"

    runtime.launch("run", _exit_after_spawning_orphan, str(grandchild_pid_path))
    _wait_for_path(grandchild_pid_path)
    grandchild_pid = int(grandchild_pid_path.read_text())
    for _ in range(500):
        if not runtime.active_run_ids():
            break
        time.sleep(0.01)

    remaining_worker = runtime._workers.get("run")
    assert runtime.active_run_ids() == (), (
        remaining_worker.state if remaining_worker is not None else None,
        remaining_worker.discovery_error if remaining_worker is not None else None,
        remaining_worker.signal_error if remaining_worker is not None else None,
        (
            remaining_worker.signal_error.__cause__
            if remaining_worker is not None and remaining_worker.signal_error is not None
            else None
        ),
        remaining_worker.owned_pids if remaining_worker is not None else None,
    )
    assert _process_is_gone_or_zombie(grandchild_pid)
    runtime.shutdown(deadline_s=1, cooperative_grace_s=0)


@pytest.mark.skipif(os.name != "posix", reason="process groups require POSIX")
def test_callback_exception_cannot_suppress_durable_exit_transition(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put(
        "run",
        {"id": "run", "status": "running", "run_dir": str(tmp_path / "run")},
    )
    runtime = WorkerRuntime(store, owner="runtime")
    callback_called = threading.Event()

    def raise_from_callback(_run_id: str) -> None:
        callback_called.set()
        raise RuntimeError("callback failed")

    runtime.launch("run", _exit_without_projection, on_complete=raise_from_callback)
    assert callback_called.wait(timeout=3)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        current = store.get("run")
        if current["status"] == "error" and not current["worker_active"]:
            break
        time.sleep(0.01)
    else:
        pytest.fail("callback exception suppressed the durable exit transition")
    runtime.shutdown(deadline_s=1, cooperative_grace_s=0)


@pytest.mark.skipif(os.name != "posix", reason="JobStore locking requires POSIX")
def test_contended_claim_does_not_hold_shutdown_lifecycle_condition(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put(
        "run",
        {"id": "run", "status": "running", "run_dir": str(tmp_path / "run")},
    )
    runtime = WorkerRuntime(store, owner="runtime")
    lock_entered = tmp_path / "claim-lock-entered"
    lock_release = tmp_path / "claim-lock-release"
    holder = _start_lock_holder(store.lock_path, lock_entered, lock_release)
    errors: list[BaseException] = []

    def launch() -> None:
        try:
            runtime.launch("run", _exit_without_projection)
        except BaseException as exc:
            errors.append(exc)

    try:
        _wait_for_path(lock_entered)
        launcher = threading.Thread(target=launch)
        launcher.start()
        for _ in range(500):
            if "run" in runtime.active_run_ids():
                break
            time.sleep(0.01)
        started = time.monotonic()
        with pytest.raises(RuntimeError, match="claim:run"):
            runtime.shutdown(deadline_s=0.15, cooperative_grace_s=0)
        assert time.monotonic() - started < 0.3
        assert launcher.is_alive()
    finally:
        lock_release.write_text("release")
        holder.wait(timeout=3)

    launcher.join(timeout=3)
    assert not launcher.is_alive()
    assert errors and isinstance(errors[0], RuntimeError)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        current = store.get("run")
        if current["status"] == "error" and not current["worker_active"]:
            break
        time.sleep(0.01)
    else:
        pytest.fail("interrupted claim was not durably fenced")


@pytest.mark.skipif(os.name != "posix", reason="JobStore locking requires POSIX")
def test_contended_recovery_claim_is_an_explicit_shutdown_survivor(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put(
        "run",
        {"id": "run", "status": "running", "run_dir": str(tmp_path / "run")},
    )
    runtime = WorkerRuntime(store, owner="runtime")
    lock_entered = tmp_path / "recovery-lock-entered"
    lock_release = tmp_path / "recovery-lock-release"
    holder = _start_lock_holder(store.lock_path, lock_entered, lock_release)
    errors: list[BaseException] = []

    def claim() -> None:
        try:
            runtime.claim_recoverable()
        except BaseException as exc:
            errors.append(exc)

    try:
        _wait_for_path(lock_entered)
        claimer = threading.Thread(target=claim)
        claimer.start()
        for _ in range(500):
            if "recovery-claim" in runtime.active_run_ids():
                break
            time.sleep(0.01)
        started = time.monotonic()
        with pytest.raises(RuntimeError, match="recovery-claim"):
            runtime.shutdown(deadline_s=0.15, cooperative_grace_s=0)
        assert time.monotonic() - started < 0.3
        assert claimer.is_alive()
    finally:
        lock_release.write_text("release")
        holder.wait(timeout=3)

    claimer.join(timeout=3)
    assert not claimer.is_alive()
    assert errors and isinstance(errors[0], RuntimeError)


@pytest.mark.skipif(os.name != "posix", reason="process groups require POSIX")
def test_shutdown_deadline_survives_contended_jobstore_lock(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put(
        "run",
        {"id": "run", "status": "running", "run_dir": str(tmp_path / "run")},
    )
    runtime = WorkerRuntime(store, owner="runtime")
    entered = tmp_path / "entered"
    grandchild_pid_path = tmp_path / "grandchild.pid"
    lease = runtime.launch(
        "run",
        _noncooperative_tree,
        str(entered),
        str(grandchild_pid_path),
    )
    _wait_for_path(entered)
    _wait_for_path(grandchild_pid_path)
    grandchild_pid = int(grandchild_pid_path.read_text())
    lock_entered = tmp_path / "lock-entered"
    lock_release = tmp_path / "lock-release"
    holder = _start_lock_holder(store.lock_path, lock_entered, lock_release)
    try:
        _wait_for_path(lock_entered)
        started = time.monotonic()
        runtime.shutdown(deadline_s=0.35, cooperative_grace_s=0)
        assert time.monotonic() - started < 0.7
        assert runtime.active_run_ids() == ()
        for _ in range(200):
            if _process_is_gone_or_zombie(grandchild_pid):
                break
            time.sleep(0.01)
        assert _process_is_gone_or_zombie(grandchild_pid)
    finally:
        lock_release.write_text("release")
        holder.wait(timeout=3)

    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        fenced = store.get("run")
        if fenced["worker_epoch"] == lease.epoch + 1:
            break
        time.sleep(0.01)
    else:
        pytest.fail("deferred shutdown fence did not persist after lock release")
    assert fenced["status"] == "recovering"
    assert fenced["worker_active"] is False


@pytest.mark.skipif(os.name != "posix", reason="process groups require POSIX")
def test_shutdown_reports_a_live_direct_child_at_deadline(
    tmp_path, monkeypatch
) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put(
        "run",
        {"id": "run", "status": "running", "run_dir": str(tmp_path / "run")},
    )
    runtime = WorkerRuntime(store, owner="runtime")
    entered = tmp_path / "entered"
    grandchild_pid_path = tmp_path / "grandchild.pid"
    runtime.launch(
        "run",
        _noncooperative_tree,
        str(entered),
        str(grandchild_pid_path),
    )
    _wait_for_path(entered)
    worker = runtime._workers["run"]

    try:
        with monkeypatch.context() as scoped:
            scoped.setattr(
                WorkerRuntime,
                "_signal_process_tree",
                staticmethod(lambda _worker, _signal, **_kwargs: None),
            )
            with pytest.raises(RuntimeError, match=r"live managed processes: .*run"):
                runtime.shutdown(deadline_s=0.15, cooperative_grace_s=0)
    finally:
        runtime._signal_process_tree(worker, signal.SIGKILL)
        cleanup_deadline = time.monotonic() + 3
        while worker.process.is_alive() and time.monotonic() < cleanup_deadline:
            worker.process.join(timeout=0.05)
    assert not worker.process.is_alive()


@pytest.mark.skipif(os.name != "posix", reason="managed workers require POSIX")
def test_shutdown_interrupts_readiness_handshake_and_is_repeatable(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put(
        "run",
        {"id": "run", "status": "running", "run_dir": str(tmp_path / "run")},
    )
    runtime = WorkerRuntime(
        store,
        owner="runtime",
        ready_timeout_s=5,
        child_ready_delay_s=2,
    )
    errors: list[BaseException] = []

    def launch() -> None:
        try:
            runtime.launch("run", _finish, str(store.path))
        except BaseException as exc:  # test captures the launch/shutdown race
            errors.append(exc)

    launcher = threading.Thread(target=launch)
    launcher.start()
    for _ in range(200):
        current = store.get("run")
        if current and current.get("worker_active"):
            break
        time.sleep(0.01)
    else:
        pytest.fail("launch never claimed its durable lease")

    started = time.monotonic()
    try:
        runtime.shutdown(deadline_s=0.7, cooperative_grace_s=0)
    except RuntimeError as exc:
        assert "run" in str(exc)
    launcher.join(timeout=2)
    assert not launcher.is_alive()
    cleanup_deadline = time.monotonic() + 2
    while runtime.active_run_ids() and time.monotonic() < cleanup_deadline:
        time.sleep(0.01)
    runtime.shutdown(deadline_s=0.7, cooperative_grace_s=0)
    assert time.monotonic() - started < 1.2
    assert errors and isinstance(errors[0], RuntimeError)
    assert runtime.active_run_ids() == ()
    assert store.get("run")["status"] in {"recovering", "error"}
    assert store.get("run")["worker_active"] is False


def test_unpicklable_target_launch_failure_has_no_phantom_worker(tmp_path) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put("run", {"id": "run", "status": "running"})
    runtime = WorkerRuntime(store, owner="runtime")

    with pytest.raises(RuntimeError, match="failed to start"):
        runtime.launch("run", lambda _lease: None)

    failed = store.get("run")
    assert failed["status"] == "error"
    assert failed["worker_active"] is False
    assert runtime.active_run_ids() == ()
    runtime.shutdown(deadline_s=1, cooperative_grace_s=0)


@pytest.mark.skipif(os.name != "posix", reason="managed workers require POSIX")
def test_worker_allocation_failure_cleans_claim_and_lease(tmp_path, monkeypatch) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put("run", {"id": "run", "status": "running"})
    runtime = WorkerRuntime(store, owner="runtime")

    def fail_pipe(*_args, **_kwargs):
        raise OSError("pipe allocation failed")

    monkeypatch.setattr(runtime._context, "Pipe", fail_pipe)
    with pytest.raises(RuntimeError, match="failed to start"):
        runtime.launch("run", _exit_without_projection)

    failed = store.get("run")
    assert failed["status"] == "error"
    assert failed["worker_active"] is False
    assert runtime.active_run_ids() == ()
    runtime.shutdown(deadline_s=1, cooperative_grace_s=0)


@pytest.mark.skipif(os.name != "posix", reason="managed workers require POSIX")
def test_stalled_worker_allocation_is_a_bounded_shutdown_claim_survivor(
    tmp_path, monkeypatch
) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put("run", {"id": "run", "status": "running"})
    runtime = WorkerRuntime(store, owner="runtime")
    entered = threading.Event()
    release = threading.Event()
    original_pipe = runtime._context.Pipe

    def stall_pipe(*_args, **_kwargs):
        entered.set()
        release.wait(5)
        return original_pipe(*_args, **_kwargs)

    monkeypatch.setattr(runtime._context, "Pipe", stall_pipe)
    errors: list[BaseException] = []

    def launch() -> None:
        try:
            runtime.launch("run", _exit_without_projection)
        except BaseException as exc:
            errors.append(exc)

    launcher = threading.Thread(target=launch)
    launcher.start()
    assert entered.wait(timeout=2)
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="claim:run"):
        runtime.shutdown(deadline_s=0.15, cooperative_grace_s=0)
    assert time.monotonic() - started < 0.3

    release.set()
    launcher.join(timeout=3)
    assert not launcher.is_alive()
    assert errors and isinstance(errors[0], RuntimeError)
    assert store.get("run")["worker_active"] is False


@pytest.mark.skipif(os.name != "posix", reason="managed workers require POSIX")
def test_stalled_process_start_cannot_hold_the_shutdown_condition(
    tmp_path, monkeypatch
) -> None:
    store = JobStore(tmp_path / "index.json")
    store.put("run", {"id": "run", "status": "running"})
    runtime = WorkerRuntime(store, owner="runtime")
    entered = threading.Event()
    release = threading.Event()

    class StalledProcess:
        pid = None
        exitcode = None

        def start(self) -> None:
            entered.set()
            assert release.wait(timeout=5)
            raise OSError("process start failed")

        def is_alive(self) -> bool:
            pytest.fail("shutdown inspected a Process while start was incomplete")

    monkeypatch.setattr(
        runtime._context,
        "Process",
        lambda **_kwargs: StalledProcess(),
    )
    errors: list[BaseException] = []

    def launch() -> None:
        try:
            runtime.launch("run", _exit_without_projection)
        except BaseException as exc:
            errors.append(exc)

    launcher = threading.Thread(target=launch)
    launcher.start()
    assert entered.wait(timeout=2)
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="live managed processes: run"):
        runtime.shutdown(deadline_s=0.15, cooperative_grace_s=0)
    assert time.monotonic() - started < 0.3

    release.set()
    launcher.join(timeout=3)
    assert not launcher.is_alive()
    assert errors and isinstance(errors[0], RuntimeError)
    assert store.get("run")["worker_active"] is False
    assert runtime.active_run_ids() == ()
    runtime.shutdown(deadline_s=1, cooperative_grace_s=0)
