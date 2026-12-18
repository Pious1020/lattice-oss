"""Managed child-process lifetimes over durable per-run fencing leases."""

from __future__ import annotations

import math
import multiprocessing
import errno
import os
import signal
import subprocess
import struct
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from api.jobs import JobStore, JobStoreError, WorkerLease


WorkerTarget = Callable[..., None]
CompletionCallback = Callable[[str], None]
_CANCEL_LOCAL = threading.local()


class WorkerCancelled(RuntimeError):
    """Raised cooperatively inside an owned child after cancellation."""


class WorkerSignalError(RuntimeError):
    """Raised when a known owned process cannot be signaled safely."""


class WorkerDiscoveryError(RuntimeError):
    """Raised when owned descendants cannot be enumerated for verification."""


@dataclass(frozen=True)
class _ProcessInfo:
    ppid: int
    pgid: int
    state: str
    started: str


def cancellation_requested() -> bool:
    event = getattr(_CANCEL_LOCAL, "event", None)
    return bool(event is not None and event.is_set())


def raise_if_cancelled() -> None:
    if cancellation_requested():
        raise WorkerCancelled("worker cancellation requested")


def _install_child_registration_hooks(connection: Any) -> None:
    """Report supported-runtime descendants before product code can escape."""

    if getattr(connection, "_lattice_registration_hooks", False):
        return
    reported: set[int] = set()
    sending = threading.local()

    def report(pid: int, *, source: str) -> None:
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            raise RuntimeError("worker registration produced an invalid PID")
        if pid in reported or getattr(sending, "active", False):
            return
        sending.active = True
        try:
            source_code = {"fork": 1, "popen": 2, "posix_spawn": 3, "posix_spawnp": 4}.get(source)
            if source_code is None:
                raise RuntimeError("worker registration produced an invalid source")
            connection.send_bytes(struct.pack("!BBQ", 1, source_code, pid))
            reported.add(pid)
        finally:
            sending.active = False

    def after_in_child() -> None:
        report(os.getpid(), source="fork")

    os.register_at_fork(after_in_child=after_in_child)
    original_popen = subprocess.Popen

    class RegistrationPopen(original_popen):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            if self.pid is not None:
                report(self.pid, source="popen")

    subprocess.Popen = RegistrationPopen
    for name in ("posix_spawn", "posix_spawnp"):
        original_spawn = getattr(os, name, None)
        if original_spawn is None:
            continue

        def registered_spawn(*args: Any, _original=original_spawn, _name=name, **kwargs: Any) -> int:
            pid = _original(*args, **kwargs)
            report(pid, source=_name)
            return pid

        setattr(os, name, registered_spawn)
    try:
        connection._lattice_registration_hooks = True
    except Exception:
        pass


def _child_entry(
    store_path: str,
    store_options: dict[str, int],
    lease: WorkerLease,
    target: WorkerTarget,
    args: tuple[Any, ...],
    cancellation_event,
    ready_connection,
    registration_connection,
    ready_delay_s: float,
) -> None:
    """Spawn-safe child bootstrap; no API lock descriptor is inherited."""

    child_store = JobStore(Path(store_path), **store_options)
    _CANCEL_LOCAL.event = cancellation_event
    try:
        if os.name != "posix":  # pragma: no cover - release hosts are POSIX
            raise RuntimeError("managed worker process groups require POSIX")
        _install_child_registration_hooks(registration_connection)
        try:
            os.set_inheritable(registration_connection.fileno(), False)
        except (AttributeError, OSError):
            pass
        if ready_delay_s:
            time.sleep(ready_delay_s)
        os.setsid()
        ready_connection.send({"pid": os.getpid(), "pgid": os.getpgrp()})
        command = ready_connection.recv()
        if command != {"command": "start"}:
            raise RuntimeError("worker readiness acknowledgement was invalid")
        ready_connection.close()

        # Product targets imported from api.main must see the child-local store,
        # never the instance constructed while importing the module under spawn.
        from api import main

        main.STORE = child_store
        main._WORKER_RUNTIME = None
        raise_if_cancelled()
        try:
            with child_store.worker_update_context(lease):
                target(lease, *args)
        except WorkerCancelled:
            child_store.update_owned(
                lease,
                status="canceled",
                error="worker canceled",
            )
        except BaseException as exc:
            # Persist the exception class only. Messages may contain a local
            # filesystem path, prompt content, or provider secret.
            child_store.update_owned(
                lease,
                status="error",
                error=f"{type(exc).__name__}: worker execution failed",
            )
        else:
            child_store.update_owned(
                lease,
                status="error",
                error=(
                    "WorkerProtocolError: worker target returned without "
                    "publishing a terminal status through its lease"
                ),
            )
        finally:
            child_store.release_worker(lease)
    except BaseException as exc:
        # This covers bootstrap failures before the target boundary. It remains
        # fenced by the lease and avoids serializing exception messages.
        child_store.update_owned(
            lease,
            status="error",
            error=f"{type(exc).__name__}: worker bootstrap failed",
        )
        child_store.release_worker(lease)
        try:
            ready_connection.close()
        except OSError:
            pass
        try:
            registration_connection.close()
        except OSError:
            pass
    finally:
        if hasattr(_CANCEL_LOCAL, "event"):
            del _CANCEL_LOCAL.event


@dataclass
class _ManagedWorker:
    lease: WorkerLease
    process: Any
    cancel_event: Any
    ready_connection: Any
    registration_connection: Any
    on_complete: CompletionCallback | None
    pgid: int | None = None
    state: str = "starting"
    fence_event: threading.Event | None = None
    fence_error: BaseException | None = None
    ownership_lock: threading.Lock = field(default_factory=threading.Lock)
    owned_pids: set[int] = field(default_factory=set)
    owned_pgids: set[int] = field(default_factory=set)
    owned_starts: dict[int, str] = field(default_factory=dict)
    group_leader_starts: dict[int, str] = field(default_factory=dict)
    discovery_error: BaseException | None = None
    signal_error: BaseException | None = None
    registration_error: BaseException | None = None
    pending_registered_pids: set[int] = field(default_factory=set)
    registration_io_lock: threading.Lock = field(default_factory=threading.Lock)
    process_start_complete: threading.Event = field(default_factory=threading.Event)


class WorkerRuntime:
    """Own spawned worker processes and their complete POSIX process groups."""

    def __init__(
        self,
        store: JobStore,
        *,
        owner: str | None = None,
        ready_timeout_s: float = 10.0,
        child_ready_delay_s: float = 0.0,
        allow_synchronous_for_tests: bool = False,
    ):
        self.store = store
        self.owner = owner or f"api-{os.getpid()}-{uuid.uuid4().hex}"
        if not isinstance(self.owner, str) or not self.owner.strip():
            raise ValueError("worker runtime owner must be a non-empty string")
        self.owner = self.owner.strip()
        self.ready_timeout_s = self._finite_seconds(
            "ready_timeout_s", ready_timeout_s, minimum=0.05, maximum=120.0
        )
        self.child_ready_delay_s = self._finite_seconds(
            "child_ready_delay_s",
            child_ready_delay_s,
            minimum=0.0,
            maximum=120.0,
        )
        if not isinstance(allow_synchronous_for_tests, bool):
            raise ValueError("allow_synchronous_for_tests must be a boolean")
        self.allow_synchronous_for_tests = allow_synchronous_for_tests
        self._context = multiprocessing.get_context("spawn")
        self._condition = threading.Condition()
        self._workers: dict[str, _ManagedWorker] = {}
        self._sync_leases: dict[str, WorkerLease] = {}
        self._claims_in_flight: set[str] = set()
        self._launch_claims_in_flight: set[str] = set()
        self._recovery_claims_in_flight = 0
        self._closing = False
        self._snapshot_lock = threading.Lock()
        self._snapshot_cache: dict[int, _ProcessInfo] = {}
        self._snapshot_cache_at = 0.0
        self._tracker_stop = threading.Event()
        self._tracker_wakeup = threading.Event()
        self._tracker_thread: threading.Thread | None = None

    @staticmethod
    def _finite_seconds(
        name: str, value: float, *, minimum: float, maximum: float
    ) -> float:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not minimum <= value <= maximum
        ):
            raise ValueError(f"{name} must be between {minimum} and {maximum}")
        return float(value)

    def claim_recoverable(self) -> list[WorkerLease]:
        """Compatibility claim API; schedulers should prefer recovery queues."""

        with self._condition:
            if self._closing:
                raise RuntimeError("worker runtime is shutting down")
            self._recovery_claims_in_flight += 1
        try:
            leases = self.store.claim_recoverable(self.owner)
            with self._condition:
                interrupted = self._closing
            if interrupted:
                for lease in leases:
                    self._start_store_transition(
                        lambda lease=lease: self.store.fence_worker_for_shutdown(
                            lease, reason="API shutdown interrupted recovery claim"
                        ),
                        name=f"lattice-recovery-claim-fence-{lease.run_id}",
                    )
                raise RuntimeError("recovery claim interrupted by shutdown")
            return leases
        finally:
            with self._condition:
                self._recovery_claims_in_flight -= 1
                self._condition.notify_all()

    def _reserve(self, run_id: str) -> None:
        if self._closing:
            raise RuntimeError("worker runtime is shutting down")
        if (
            run_id in self._workers
            or run_id in self._sync_leases
            or run_id in self._claims_in_flight
        ):
            raise JobStoreError(f"run {run_id!r} already has an active worker")

    def _require_synchronous_test_mode(self, synchronous: bool) -> None:
        if synchronous and not self.allow_synchronous_for_tests:
            raise RuntimeError(
                "synchronous workers are disabled outside an explicit test runtime"
            )

    def launch(
        self,
        run_id: str,
        target: WorkerTarget,
        *args: Any,
        synchronous: bool = False,
        on_complete: CompletionCallback | None = None,
    ) -> WorkerLease:
        """Claim ``run_id`` and invoke ``target(lease, *args)`` exactly once."""

        self._require_synchronous_test_mode(synchronous)
        with self._condition:
            self._reserve(run_id)
            self._claims_in_flight.add(run_id)
        try:
            lease = self.store.claim_worker(run_id, self.owner)
        except BaseException:
            with self._condition:
                self._claims_in_flight.discard(run_id)
                self._condition.notify_all()
            raise
        with self._condition:
            interrupted = self._closing
        if interrupted:
            self._start_store_transition(
                lambda: self.store.fail_worker_launch(
                    lease, reason="API shutdown interrupted worker claim"
                ),
                name=f"lattice-worker-claim-fence-{run_id}",
            )
            with self._condition:
                self._claims_in_flight.discard(run_id)
                self._condition.notify_all()
            raise RuntimeError("worker launch interrupted by shutdown")
        return self._launch_claimed(
            lease,
            target,
            args=args,
            synchronous=synchronous,
            on_complete=on_complete,
            claim_reserved=True,
        )

    def launch_claimed(
        self,
        lease: WorkerLease,
        target: WorkerTarget,
        *args: Any,
        synchronous: bool = False,
        on_complete: CompletionCallback | None = None,
    ) -> WorkerLease:
        """Launch a lease previously claimed by this runtime."""

        self._require_synchronous_test_mode(synchronous)
        if lease.owner != self.owner:
            raise JobStoreError("recovery lease is not owned by this worker runtime")
        with self._condition:
            self._reserve(lease.run_id)
            self._claims_in_flight.add(lease.run_id)
        try:
            owned = self.store.owns_worker(lease)
        except BaseException:
            with self._condition:
                self._claims_in_flight.discard(lease.run_id)
                self._condition.notify_all()
            raise
        if not owned:
            with self._condition:
                self._claims_in_flight.discard(lease.run_id)
                self._condition.notify_all()
            raise JobStoreError("recovery lease is not owned by this worker runtime")
        with self._condition:
            interrupted = self._closing
        if interrupted:
            self._start_store_transition(
                lambda: self.store.fence_worker_for_shutdown(
                    lease, reason="API shutdown interrupted claimed worker launch"
                ),
                name=f"lattice-claimed-worker-fence-{lease.run_id}",
            )
            with self._condition:
                self._claims_in_flight.discard(lease.run_id)
                self._condition.notify_all()
            raise RuntimeError("worker launch interrupted by shutdown")
        return self._launch_claimed(
            lease,
            target,
            args=args,
            synchronous=synchronous,
            on_complete=on_complete,
            claim_reserved=True,
        )

    def _launch_claimed(
        self,
        lease: WorkerLease,
        target: WorkerTarget,
        *,
        args: tuple[Any, ...],
        synchronous: bool,
        on_complete: CompletionCallback | None,
        claim_reserved: bool = False,
    ) -> WorkerLease:
        if synchronous:
            return self._launch_synchronous(
                lease,
                target,
                args,
                claim_reserved=claim_reserved,
            )

        with self._condition:
            self._launch_claims_in_flight.add(lease.run_id)

        receive_ready = send_ready = None
        receive_registration = send_registration = None
        try:
            receive_ready, send_ready = self._context.Pipe(duplex=True)
            receive_registration, send_registration = self._context.Pipe(duplex=False)
            cancel_event = self._context.Event()
            process = self._context.Process(
                name=f"lattice-run-{lease.run_id}-epoch-{lease.epoch}",
                target=_child_entry,
                args=(
                    str(self.store.path),
                    self.store.constructor_options(),
                    lease,
                    target,
                    args,
                    cancel_event,
                    send_ready,
                    send_registration,
                    self.child_ready_delay_s,
                ),
                daemon=False,
            )
        except BaseException as exc:
            for connection in (
                send_ready,
                receive_ready,
                send_registration,
                receive_registration,
            ):
                if connection is not None:
                    try:
                        connection.close()
                    except (OSError, ValueError):
                        pass
            with self._condition:
                self._launch_claims_in_flight.discard(lease.run_id)
                self._claims_in_flight.add(lease.run_id)
                self._condition.notify_all()
            try:
                self.store.fail_worker_launch(
                    lease, reason=f"worker launch failed: {type(exc).__name__}"
                )
            except BaseException:
                pass
            finally:
                with self._condition:
                    self._claims_in_flight.discard(lease.run_id)
                    self._condition.notify_all()
            raise RuntimeError("worker process failed to start") from exc
        worker = _ManagedWorker(
            lease=lease,
            process=process,
            cancel_event=cancel_event,
            ready_connection=receive_ready,
            registration_connection=receive_registration,
            on_complete=on_complete,
        )
        try:
            with self._condition:
                if claim_reserved:
                    if self._closing:
                        raise RuntimeError("worker runtime is shutting down")
                    if (
                        lease.run_id in self._workers
                        or lease.run_id in self._sync_leases
                    ):
                        raise JobStoreError(
                            f"run {lease.run_id!r} already has an active worker"
                        )
                else:
                    self._reserve(lease.run_id)
                self._workers[lease.run_id] = worker
            # Spawning can import and pickle application code. Never hold the
            # lifecycle condition across that potentially blocking boundary;
            # shutdown observes this worker plus its explicit claim and fails
            # closed until start either succeeds or is durably rolled back.
            process.start()
            if process.pid is not None:
                with worker.ownership_lock:
                    worker.owned_pids.add(process.pid)
            worker.process_start_complete.set()
            with self._condition:
                self._claims_in_flight.discard(lease.run_id)
                self._launch_claims_in_flight.discard(lease.run_id)
                self._condition.notify_all()
            send_ready.close()
            send_registration.close()
        except BaseException as exc:
            try:
                send_ready.close()
                receive_ready.close()
                send_registration.close()
                receive_registration.close()
            except OSError:
                pass
            with self._condition:
                worker.process_start_complete.set()
                self._workers.pop(lease.run_id, None)
                self._launch_claims_in_flight.discard(lease.run_id)
                self._claims_in_flight.add(lease.run_id)
                self._condition.notify_all()
            try:
                self.store.fail_worker_launch(
                    lease, reason=f"worker launch failed: {type(exc).__name__}"
                )
            finally:
                with self._condition:
                    self._claims_in_flight.discard(lease.run_id)
                    self._condition.notify_all()
            raise RuntimeError("worker process failed to start") from exc

        monitor = threading.Thread(
            name=f"lattice-worker-monitor-{lease.run_id}",
            target=self._monitor_worker,
            args=(worker,),
            daemon=True,
        )
        monitor.start()

        ready_deadline = time.monotonic() + self.ready_timeout_s
        message = None
        while time.monotonic() < ready_deadline:
            with self._condition:
                closing = self._closing
            if closing:
                worker.cancel_event.set()
                receive_ready.close()
                self._fence_and_signal(
                    worker,
                    reason="API shutdown interrupted worker launch",
                    launch_failure=False,
                    force=True,
                )
                raise RuntimeError("worker launch interrupted by shutdown")
            if receive_ready.poll(0.02):
                try:
                    message = receive_ready.recv()
                except EOFError:
                    message = None
                break
            if not process.is_alive():
                break
        if not isinstance(message, dict):
            receive_ready.close()
            self._fence_and_signal(
                worker,
                reason="worker readiness handshake failed",
                launch_failure=True,
                force=True,
            )
            raise RuntimeError("worker readiness handshake failed")
        pid = message.get("pid")
        pgid = message.get("pgid")
        if (
            isinstance(pid, bool)
            or not isinstance(pid, int)
            or pid != process.pid
            or isinstance(pgid, bool)
            or not isinstance(pgid, int)
            or pgid != pid
        ):
            receive_ready.close()
            self._fence_and_signal(
                worker,
                reason="worker readiness identity was invalid",
                launch_failure=True,
                force=True,
            )
            raise RuntimeError("worker readiness identity was invalid")
        with self._condition:
            # The child cannot enter product code until it receives our
            # acknowledgement, so publish the validated group identity before
            # a monitor/removal or shutdown branch can observe the worker.
            worker.pgid = pgid
            with worker.ownership_lock:
                worker.owned_pids.add(pid)
                worker.owned_pgids.add(pgid)
            current = self._workers.get(lease.run_id)
            if current is not worker or self._closing:
                worker.cancel_event.set()
                interrupted = True
            else:
                worker.state = "active"
                interrupted = False
                self._condition.notify_all()
        if interrupted:
            receive_ready.close()
            self._fence_and_signal(
                worker,
                reason="API shutdown interrupted worker launch",
                launch_failure=False,
                force=True,
            )
            raise RuntimeError("worker launch interrupted by shutdown")
        try:
            self._discover_owned_descendants(
                worker,
                timeout_s=min(0.2, self.ready_timeout_s / 2),
                force=True,
            )
        except WorkerDiscoveryError as exc:
            receive_ready.close()
            self._fence_and_signal(
                worker,
                reason="worker identity snapshot failed",
                launch_failure=True,
                force=True,
            )
            raise RuntimeError("worker identity snapshot failed") from exc
        try:
            self._start_descendant_tracker(worker)
            receive_ready.send({"command": "start"})
        except (BrokenPipeError, EOFError, OSError, RuntimeError) as exc:
            receive_ready.close()
            self._fence_and_signal(
                worker,
                reason="worker readiness acknowledgement failed",
                launch_failure=True,
                force=True,
            )
            raise RuntimeError("worker readiness acknowledgement failed") from exc
        receive_ready.close()
        return lease

    def _launch_synchronous(
        self,
        lease: WorkerLease,
        target: WorkerTarget,
        args: tuple[Any, ...],
        *,
        claim_reserved: bool,
    ) -> WorkerLease:
        with self._condition:
            if claim_reserved:
                if self._closing:
                    interrupted = True
                    self._claims_in_flight.discard(lease.run_id)
                elif lease.run_id in self._workers or lease.run_id in self._sync_leases:
                    raise JobStoreError(
                        f"run {lease.run_id!r} already has an active worker"
                    )
                else:
                    interrupted = False
                    self._claims_in_flight.discard(lease.run_id)
            else:
                self._reserve(lease.run_id)
                interrupted = False
            if interrupted:
                lease_registered = False
            else:
                self._sync_leases[lease.run_id] = lease
                lease_registered = True
        if not lease_registered:
            self._start_store_transition(
                lambda: self.store.fence_worker_for_shutdown(
                    lease, reason="API shutdown interrupted synchronous worker launch"
                ),
                name=f"lattice-sync-worker-launch-fence-{lease.run_id}",
            )
            with self._condition:
                self._claims_in_flight.discard(lease.run_id)
                self._condition.notify_all()
            raise RuntimeError("worker launch interrupted by shutdown")
        try:
            self._invoke_synchronous(lease, target, args)
        finally:
            with self._condition:
                self._sync_leases.pop(lease.run_id, None)
                self._condition.notify_all()
        return lease

    def _invoke_synchronous(
        self, lease: WorkerLease, target: WorkerTarget, args: tuple[Any, ...]
    ) -> None:
        try:
            with self.store.worker_update_context(lease):
                target(lease, *args)
        except WorkerCancelled:
            self.store.update_owned(lease, status="canceled", error="worker canceled")
        except Exception as exc:
            self.store.update_owned(
                lease,
                status="error",
                error=f"{type(exc).__name__}: worker execution failed",
            )
        else:
            self.store.update_owned(
                lease,
                status="error",
                error=(
                    "WorkerProtocolError: worker target returned without "
                    "publishing a terminal status through its lease"
                ),
            )
        finally:
            self.store.release_worker(lease)

    @staticmethod
    def _process_snapshot(*, timeout_s: float) -> dict[int, _ProcessInfo]:
        if timeout_s <= 0:
            raise WorkerDiscoveryError("owned process discovery deadline expired")
        try:
            result = subprocess.run(
                ["ps", "-axo", "pid=,ppid=,pgid=,stat=,lstart="],
                check=True,
                capture_output=True,
                text=True,
                timeout=timeout_s,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorkerDiscoveryError("owned process discovery failed") from exc
        snapshot: dict[int, _ProcessInfo] = {}
        for raw_line in result.stdout.splitlines():
            fields = raw_line.split(None, 4)
            if len(fields) != 5:
                continue
            try:
                pid, ppid, pgid = (int(value) for value in fields[:3])
            except ValueError:
                continue
            snapshot[pid] = _ProcessInfo(
                ppid=ppid,
                pgid=pgid,
                state=fields[3],
                started=fields[4],
            )
        return snapshot

    def _shared_process_snapshot(
        self,
        *,
        timeout_s: float,
        max_age_s: float = 0.05,
        force: bool = False,
    ) -> dict[int, _ProcessInfo]:
        started = time.monotonic()
        if timeout_s <= 0 or not self._snapshot_lock.acquire(timeout=timeout_s):
            raise WorkerDiscoveryError("owned process discovery deadline expired")
        try:
            now = time.monotonic()
            if (
                not force
                and self._snapshot_cache
                and now - self._snapshot_cache_at <= max_age_s
            ):
                return self._snapshot_cache
            remaining = timeout_s - (time.monotonic() - started)
            snapshot = self._process_snapshot(timeout_s=remaining)
            self._snapshot_cache = snapshot
            self._snapshot_cache_at = time.monotonic()
            return snapshot
        finally:
            self._snapshot_lock.release()

    @staticmethod
    def _record_owned_from_snapshot(
        worker: _ManagedWorker,
        snapshot: dict[int, _ProcessInfo],
    ) -> None:
        with worker.ownership_lock:
            owned_pids = set(worker.owned_pids)
            owned_pgids = set(worker.owned_pgids)
            owned_starts = dict(worker.owned_starts)
            group_leader_starts = dict(worker.group_leader_starts)
            registered = set(worker.pending_registered_pids)
        bound_registered: set[int] = set()
        for pid in registered:
            details = snapshot.get(pid)
            if details is not None and pid != os.getpid():
                bound_registered.add(pid)
                owned_pids.add(pid)
                owned_starts[pid] = details.started
                owned_pgids.add(details.pgid)
                if details.pgid == pid:
                    group_leader_starts[pid] = details.started
        root_pid = worker.process.pid
        if root_pid is not None and (root_info := snapshot.get(root_pid)) is not None:
            expected_start = owned_starts.get(root_pid)
            if expected_start is None or expected_start == root_info.started:
                owned_pids.add(root_pid)
                owned_starts[root_pid] = root_info.started
                owned_pgids.add(root_info.pgid)
                if root_info.pgid == root_pid:
                    group_leader_starts[root_info.pgid] = root_info.started

        live_owned = {
            pid
            for pid in owned_pids
            if (details := snapshot.get(pid)) is not None
            and owned_starts.get(pid) == details.started
        }
        valid_pgids = {
            pgid
            for pgid in owned_pgids
            if (expected := group_leader_starts.get(pgid)) is not None
            and (
                (leader := snapshot.get(pgid)) is None
                or leader.started == expected
                or any(
                    (details := snapshot.get(pid)) is not None
                    and details.pgid == pgid
                    for pid in live_owned
                )
            )
        }

        changed = True
        while changed:
            changed = False
            for pid, details in snapshot.items():
                if pid == os.getpid() or pid in live_owned:
                    continue
                previous_start = owned_starts.get(pid)
                if previous_start is not None and previous_start != details.started:
                    continue
                if details.ppid in live_owned or details.pgid in valid_pgids:
                    owned_pids.add(pid)
                    live_owned.add(pid)
                    owned_starts[pid] = details.started
                    owned_pgids.add(details.pgid)
                    if details.pgid == pid:
                        group_leader_starts[details.pgid] = details.started
                    valid_pgids.add(details.pgid)
                    changed = True
        own_group = os.getpgrp()
        owned_pgids.discard(own_group)
        valid_pgids.discard(own_group)
        owned_pids.discard(os.getpid())
        owned_starts.pop(os.getpid(), None)
        with worker.ownership_lock:
            worker.owned_pids.update(owned_pids)
            worker.owned_pgids.update(owned_pgids)
            worker.owned_starts.update(owned_starts)
            worker.group_leader_starts.update(group_leader_starts)
            worker.pending_registered_pids.difference_update(bound_registered)
            worker.discovery_error = None

    def _drain_registrations(self, worker: _ManagedWorker, *, timeout_s: float = 0.0) -> None:
        """Synchronously consume child PID registrations before a fresh snapshot."""

        with self._condition:
            if self._workers.get(worker.lease.run_id) is not worker:
                # Monitor removal occurs only after the direct child and every
                # registered descendant are proven quiescent.  A tracker or
                # shutdown snapshot may still hold this retired object.
                return
        with worker.registration_io_lock:
            connection = worker.registration_connection
            deadline = time.monotonic() + max(0.0, timeout_s)
            first = True
            while True:
                wait = max(0.0, deadline - time.monotonic()) if first else 0.0
                first = False
                try:
                    if not connection.poll(wait):
                        return
                    frame = connection.recv_bytes()
                except EOFError:
                    with worker.ownership_lock:
                        if worker.process.is_alive() and not self._closing:
                            worker.registration_error = WorkerDiscoveryError(
                                "worker registration channel closed while worker was alive"
                            )
                    return
                except (OSError, ValueError):
                    with worker.ownership_lock:
                        worker.registration_error = WorkerDiscoveryError(
                            "worker registration channel failed"
                        )
                    return
                if not isinstance(frame, bytes) or len(frame) != 10:
                    with worker.ownership_lock:
                        worker.registration_error = WorkerDiscoveryError(
                            "worker registration protocol failed"
                        )
                    return
                version, source_code, pid = struct.unpack("!BBQ", frame)
                if version != 1 or source_code not in {1, 2, 3, 4} or pid <= 0:
                    with worker.ownership_lock:
                        worker.registration_error = WorkerDiscoveryError(
                            "worker registration protocol failed"
                        )
                    return
                with worker.ownership_lock:
                    worker.pending_registered_pids.add(pid)

    def _discover_owned_descendants(
        self,
        worker: _ManagedWorker,
        *,
        timeout_s: float,
        force: bool = False,
    ) -> dict[int, _ProcessInfo]:
        self._drain_registrations(worker)
        try:
            snapshot = self._shared_process_snapshot(
                timeout_s=timeout_s,
                force=force,
            )
        except WorkerDiscoveryError as exc:
            with worker.ownership_lock:
                worker.discovery_error = exc
            raise
        self._record_owned_from_snapshot(worker, snapshot)
        return snapshot

    def _start_descendant_tracker(self, worker: _ManagedWorker) -> None:
        del worker
        with self._condition:
            if self._closing:
                raise RuntimeError("worker runtime is shutting down")
            tracker = self._tracker_thread
            if tracker is None:
                tracker = threading.Thread(
                    target=self._descendant_tracker_loop,
                    name="lattice-worker-descendant-tracker",
                    daemon=True,
                )
                self._tracker_thread = tracker
                tracker.start()
            self._tracker_wakeup.set()

    def _descendant_tracker_loop(self) -> None:
        while not self._tracker_stop.is_set():
            with self._condition:
                workers = tuple(self._workers.values())
            if not workers:
                self._tracker_wakeup.wait(0.5)
                self._tracker_wakeup.clear()
                continue
            for worker in workers:
                self._drain_registrations(worker)
            try:
                snapshot = self._shared_process_snapshot(
                    timeout_s=0.2,
                    max_age_s=0.0,
                    force=True,
                )
            except WorkerDiscoveryError as exc:
                for worker in workers:
                    with worker.ownership_lock:
                        worker.discovery_error = exc
            else:
                for worker in workers:
                    self._record_owned_from_snapshot(worker, snapshot)
            self._tracker_wakeup.wait(0.1)
            self._tracker_wakeup.clear()

    def _signal_process_tree(
        self,
        worker: _ManagedWorker,
        sig: int,
        *,
        snapshot: dict[int, _ProcessInfo] | None = None,
    ) -> None:
        process = worker.process
        with worker.ownership_lock:
            pids = set(worker.owned_pids)
            pgids = set(worker.owned_pgids)
            owned_starts = dict(worker.owned_starts)
            group_leader_starts = dict(worker.group_leader_starts)
        if snapshot is not None:
            pids = {
                pid
                for pid in pids
                if (details := snapshot.get(pid)) is not None
                and owned_starts.get(pid) == details.started
                and not details.state.startswith("Z")
            }
            pgids = {
                pgid
                for pgid in pgids
                if (leader := snapshot.get(pgid)) is None
                or group_leader_starts.get(pgid) == leader.started
                if any(
                    pid in pids and details.pgid == pgid
                    for pid, details in snapshot.items()
                )
            }
        else:
            # Without a current identity snapshot, only the multiprocessing
            # handle can prove a PID still belongs to this runtime. Never use
            # historical descendant integers after possible PID/PGID reuse.
            if process.pid is not None and process.is_alive():
                pids = {process.pid}
                pgids = {worker.pgid} if worker.pgid is not None else set()
            else:
                pids = set()
                pgids = set()
        own_pid = os.getpid()
        own_group = os.getpgrp()
        errors: list[BaseException] = []
        for pgid in sorted(pgids):
            if pgid <= 0 or pgid == own_group:
                errors.append(WorkerSignalError("refused to signal an unsafe process group"))
                continue
            try:
                os.killpg(pgid, sig)
            except ProcessLookupError:
                continue
            except OSError as exc:
                if exc.errno != errno.ESRCH:
                    errors.append(exc)
        for pid in sorted(pids):
            if pid <= 0 or pid == own_pid:
                errors.append(WorkerSignalError("refused to signal an unsafe process"))
                continue
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                continue
            except OSError as exc:
                if exc.errno != errno.ESRCH:
                    errors.append(exc)
        if errors:
            raise WorkerSignalError(
                f"failed to signal {len(errors)} owned process identities"
            ) from errors[0]

    def _signal_owned(
        self,
        worker: _ManagedWorker,
        sig: int,
        *,
        discovery_timeout_s: float = 0.1,
    ) -> None:
        with self._condition:
            if self._workers.get(worker.lease.run_id) is not worker:
                return
        if not worker.process_start_complete.is_set():
            return
        self._drain_registrations(worker)
        snapshot = None
        with worker.ownership_lock:
            has_pending_registration = bool(worker.pending_registered_pids)
            registration_error = worker.registration_error
        if discovery_timeout_s > 0 or has_pending_registration:
            try:
                snapshot = self._discover_owned_descendants(
                    worker,
                    timeout_s=max(0.001, discovery_timeout_s),
                    force=True,
                )
            except WorkerDiscoveryError as exc:
                with worker.ownership_lock:
                    worker.discovery_error = exc
        with worker.ownership_lock:
            registration_error = worker.registration_error
        if registration_error is not None:
            with worker.ownership_lock:
                worker.signal_error = registration_error
        try:
            self._signal_process_tree(worker, sig, snapshot=snapshot)
        except WorkerSignalError as exc:
            with worker.ownership_lock:
                worker.signal_error = exc
        else:
            with worker.ownership_lock:
                if worker.registration_error is None:
                    worker.signal_error = None

    def _alive_owned_pids(
        self,
        worker: _ManagedWorker,
        *,
        timeout_s: float,
    ) -> tuple[int, ...]:
        snapshot = self._discover_owned_descendants(worker, timeout_s=timeout_s)
        with worker.ownership_lock:
            owned_pids = set(worker.owned_pids)
            owned_starts = dict(worker.owned_starts)
        return tuple(
            sorted(
                pid
                for pid in owned_pids
                if (details := snapshot.get(pid)) is not None
                and owned_starts.get(pid) == details.started
                and not details.state.startswith("Z")
            )
        )

    def _reap_owned_until(self, worker: _ManagedWorker, *, deadline: float) -> bool:
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            try:
                alive = self._alive_owned_pids(
                    worker,
                    timeout_s=min(0.1, max(0.001, remaining)),
                )
            except WorkerDiscoveryError:
                return False
            if not alive:
                return True
            self._signal_owned(
                worker,
                signal.SIGKILL,
                discovery_timeout_s=min(
                    0.05,
                    max(0.0, deadline - time.monotonic()),
                ),
            )
            time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))
        return False

    def _monitor_worker(self, worker: _ManagedWorker) -> None:
        worker.process.join()
        exitcode = worker.process.exitcode

        # A target can leave descendants behind even after its direct child
        # exits (including descendants that created their own session). Refresh
        # the tracked tree and prove it quiescent before forgetting ownership.
        self._signal_owned(worker, signal.SIGKILL)
        cleaned = self._reap_owned_until(worker, deadline=time.monotonic() + 0.5)
        with worker.ownership_lock:
            cleaned = cleaned and worker.signal_error is None
        callback = None
        with self._condition:
            current = self._workers.get(worker.lease.run_id)
            if current is worker and cleaned:
                del self._workers[worker.lease.run_id]
                callback = worker.on_complete
                removed = True
            elif current is worker:
                worker.state = "cleanup_failed"
                removed = False
            else:
                removed = False
            self._condition.notify_all()
        if removed:
            with worker.registration_io_lock:
                try:
                    worker.registration_connection.close()
                except (OSError, ValueError):
                    pass

        # Do not let file-lock contention delay process-group cleanup, slot
        # release, or shutdown completion. This transition is a no-op when the
        # child already published a terminal state through its current lease.
        error = (
            "WorkerProtocolError: worker exited without a durable terminal projection"
            if exitcode in (0, None)
            else "WorkerProcessError: worker process exited unexpectedly"
        )
        try:
            if callback is not None:
                callback(worker.lease.run_id)
        except BaseException:
            # Completion callbacks are advisory scheduling hooks. They cannot
            # suppress the durable transition for an exited worker.
            pass
        finally:
            self._start_store_transition(
                lambda: self._mark_exited_worker(worker, error=error),
                name=f"lattice-worker-exit-fence-{worker.lease.run_id}",
            )

    def _mark_exited_worker(self, worker: _ManagedWorker, *, error: str) -> None:
        self.store.update_owned(worker.lease, status="error", error=error)
        self.store.release_worker(worker.lease)

    def cancel(self, run_id: str, *, reason: str) -> bool:
        """Request cooperative cancellation; hard shutdown remains deadline-bound."""

        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("cancellation reason must be non-empty")
        with self._condition:
            worker = self._workers.get(run_id)
            if worker is None:
                return False
            worker.cancel_event.set()
            return True

    def shutdown(
        self,
        *,
        deadline_s: float = 10.0,
        cooperative_grace_s: float = 2.0,
    ) -> None:
        """Reject work, request cancellation, then fence and kill by deadline."""

        deadline_s = self._finite_seconds(
            "deadline_s", deadline_s, minimum=0.05, maximum=300.0
        )
        cooperative_grace_s = self._finite_seconds(
            "cooperative_grace_s",
            cooperative_grace_s,
            minimum=0.0,
            maximum=deadline_s,
        )
        started = time.monotonic()
        deadline = started + deadline_s
        # Always retain a small hard-stop/reap window, even when callers set
        # cooperative grace equal to the entire shutdown deadline.
        hard_stop_reserve = min(0.2, max(0.02, deadline_s / 4))
        grace_deadline = min(
            started + cooperative_grace_s,
            deadline - hard_stop_reserve,
        )
        with self._condition:
            self._closing = True
            workers = list(self._workers.values())
            for worker in workers:
                worker.cancel_event.set()
                # Once a managed worker record exists, its claim is represented
                # by that record; do not let the launch handshake race extend
                # shutdown verification.
                if worker.process_start_complete.is_set():
                    self._claims_in_flight.discard(worker.lease.run_id)
            self._condition.notify_all()

        self._wait_until(grace_deadline)
        with self._condition:
            survivors = list(self._workers.values())

        # Begin all durable fences in parallel. JobStore deliberately uses a
        # blocking cross-process flock; keeping those calls on daemon threads
        # prevents an unrelated lock holder from defeating this process
        # lifetime deadline. An unfenced live worker is killed immediately,
        # while the queued durable transition completes when the lock opens.
        fence_events = [
            self._begin_fence(
                worker,
                reason="API shutdown deadline required worker termination",
                launch_failure=False,
            )
            for worker in survivors
        ]
        remaining = max(0.0, deadline - time.monotonic())
        fence_deadline = min(deadline, time.monotonic() + min(0.1, remaining / 4))
        self._wait_for_events(fence_events, fence_deadline)
        for index, worker in enumerate(survivors):
            fence_complete = (
                worker.fence_event is not None
                and worker.fence_event.is_set()
                and worker.fence_error is None
            )
            workers_left = len(survivors) - index
            discovery_budget = max(
                0.0,
                (deadline - time.monotonic()) / max(1, workers_left + 1),
            )
            self._signal_owned(
                worker,
                signal.SIGTERM if fence_complete else signal.SIGKILL,
                discovery_timeout_s=min(0.05, discovery_budget),
            )

        # Leave the hard-stop reserve for an unconditional SIGKILL, monitor
        # reap, final identity snapshot, and tracker join. Workers removed by a monitor remain in the
        # original snapshot below so their proven process groups are signaled
        # again without relying on the active-worker dictionary.
        term_deadline = max(time.monotonic(), deadline - hard_stop_reserve)
        self._wait_until(term_deadline)
        for worker in workers:
            if worker.process_start_complete.is_set() and worker.process.is_alive():
                try:
                    worker.process.kill()
                except (AttributeError, OSError):
                    pass
            self._signal_owned(
                worker,
                signal.SIGKILL,
                discovery_timeout_s=0.0,
            )
        tracker_join_reserve = min(0.05, max(0.005, deadline_s / 10))
        verification_reserve = min(0.05, max(0.005, deadline_s / 10))
        verification_deadline = deadline - tracker_join_reserve
        reap_deadline = verification_deadline - verification_reserve
        self._wait_until(reap_deadline)

        # Refresh multiprocessing's state after the monitor's join and make a
        # live direct-child survivor an explicit shutdown failure. The final
        # nonblocking SIGKILL remains safe on repeat shutdown calls.
        live_survivors: list[str] = []
        for worker in workers:
            with self._condition:
                if self._workers.get(worker.lease.run_id) is not worker:
                    continue
            if not worker.process_start_complete.is_set():
                live_survivors.append(worker.lease.run_id)
                continue
            if worker.process.is_alive():
                try:
                    worker.process.kill()
                except (AttributeError, OSError):
                    pass
            self._signal_owned(
                worker,
                signal.SIGKILL,
                discovery_timeout_s=0.0,
            )
            worker.process.join(timeout=min(0.05, max(0.0, verification_deadline - time.monotonic())))
            with self._condition:
                if self._workers.get(worker.lease.run_id) is not worker:
                    continue
            if worker.process.is_alive():
                live_survivors.append(worker.lease.run_id)
                continue
            if worker.state == "starting":
                # Readiness was never acknowledged, so product code could not
                # have created descendants; the direct child is fully reaped.
                continue
            remaining = verification_deadline - time.monotonic()
            if remaining <= 0:
                live_survivors.append(worker.lease.run_id)
                continue
            try:
                alive_descendants = self._alive_owned_pids(
                    worker,
                    timeout_s=min(0.1, remaining),
                )
            except WorkerDiscoveryError:
                live_survivors.append(worker.lease.run_id)
                continue
            with worker.ownership_lock:
                signal_failed = worker.signal_error is not None
            if alive_descendants or signal_failed:
                live_survivors.append(worker.lease.run_id)

        # Synchronous mode is test-only and cannot be OS-terminated. Fence it
        # asynchronously so a contended JobStore lock cannot extend shutdown.
        with self._condition:
            synchronous = list(self._sync_leases.values())
        for lease in synchronous:
            self._start_store_transition(
                lambda lease=lease: self.store.fence_worker_for_shutdown(
                    lease, reason="API shutdown fenced synchronous test work"
                ),
                name=f"lattice-sync-worker-fence-{lease.run_id}",
            )

        with self._condition:
            synchronous_survivors = tuple(sorted(self._sync_leases))
            claim_survivors = tuple(
                f"claim:{run_id}" for run_id in sorted(self._claims_in_flight)
            )
            if self._recovery_claims_in_flight:
                claim_survivors += ("recovery-claim",)
        live_survivors.extend(synchronous_survivors)
        for survivor in claim_survivors:
            run_id = survivor.removeprefix("claim:")
            # A claim in the launch handshake is represented separately; the
            # launcher will fence/finish it after the process lifetime is cut
            # off. Contended claims remain explicit shutdown survivors.
            with self._condition:
                represented = run_id in self._workers
            if represented:
                continue
            live_survivors.append(survivor)
        self._tracker_stop.set()
        self._tracker_wakeup.set()
        tracker = self._tracker_thread
        if tracker is not None:
            tracker.join(timeout=max(0.0, deadline - time.monotonic()))
            if tracker.is_alive():
                live_survivors.append("descendant-tracker")

        if live_survivors:
            raise RuntimeError(
                "worker shutdown deadline expired with live managed processes: "
                + ", ".join(sorted(set(live_survivors)))
            )

    def _wait_until(self, deadline: float) -> None:
        with self._condition:
            while self._workers and time.monotonic() < deadline:
                self._condition.wait(timeout=min(0.05, deadline - time.monotonic()))

    @staticmethod
    def _wait_for_events(events: list[threading.Event], deadline: float) -> None:
        pending = list(events)
        while pending and time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            pending[0].wait(timeout=min(0.01, remaining))
            pending = [event for event in pending if not event.is_set()]

    @staticmethod
    def _start_store_transition(
        transition: Callable[[], object], *, name: str
    ) -> threading.Event:
        completed = threading.Event()

        def invoke() -> None:
            try:
                transition()
            except BaseException:
                # The worker is still killed below. Store failures remain
                # fail-closed because no stale process survives to publish.
                pass
            finally:
                completed.set()

        threading.Thread(target=invoke, name=name, daemon=True).start()
        return completed

    def _begin_fence(
        self,
        worker: _ManagedWorker,
        *,
        reason: str,
        launch_failure: bool,
    ) -> threading.Event:
        with self._condition:
            if worker.fence_event is not None:
                return worker.fence_event
            completed = threading.Event()
            worker.fence_event = completed

        def fence() -> None:
            try:
                if launch_failure:
                    self.store.fail_worker_launch(worker.lease, reason=reason)
                else:
                    self.store.fence_worker_for_shutdown(worker.lease, reason=reason)
            except BaseException as exc:
                worker.fence_error = exc
            finally:
                completed.set()

        threading.Thread(
            target=fence,
            name=f"lattice-worker-fence-{worker.lease.run_id}",
            daemon=True,
        ).start()
        return completed

    def _fence_and_signal(
        self,
        worker: _ManagedWorker,
        *,
        reason: str,
        launch_failure: bool,
        force: bool,
    ) -> None:
        completed = self._begin_fence(
            worker,
            reason=reason,
            launch_failure=launch_failure,
        )
        completed.wait(timeout=min(0.1, self.ready_timeout_s / 4))
        fence_complete = completed.is_set() and worker.fence_error is None
        self._signal_owned(
            worker,
            signal.SIGKILL if force or not fence_complete else signal.SIGTERM,
        )

    def active_run_ids(self) -> tuple[str, ...]:
        with self._condition:
            return tuple(
                sorted(
                    {
                        *self._workers,
                        *self._sync_leases,
                        *self._claims_in_flight,
                        *(
                            {"recovery-claim"}
                            if self._recovery_claims_in_flight
                            else set()
                        ),
                    }
                )
            )
