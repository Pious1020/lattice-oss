"""Process-wide bounded admission and fair scheduling for mutable API work."""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any, Protocol

from api.jobs import JobStore, JobStoreError, is_canonical_job_id


WorkTarget = Callable[..., None]
CompletionCallback = Callable[[str], None]


class WorkerLauncher(Protocol):
    def launch(
        self,
        run_id: str,
        target: WorkTarget,
        *args: Any,
        synchronous: bool = False,
        on_complete: CompletionCallback | None = None,
    ) -> Any: ...

    def cancel(self, run_id: str, *, reason: str) -> bool: ...

    def shutdown(
        self, *, deadline_s: float, cooperative_grace_s: float
    ) -> None: ...


@dataclass
class AdmissionError(Exception):
    """Stable overload response independent of worker implementation details."""

    status_code: int
    code: str
    message: str
    retry_after: int

    def envelope(self) -> dict[str, dict[str, str]]:
        return {"error": {"code": self.code, "message": self.message}}


class IdempotencyConflict(Exception):
    """A durable request ID was reused for a different request body."""

    code = "idempotency_conflict"
    message = "Idempotency-Key was reused for a different request"


@dataclass(frozen=True)
class Submission:
    run_id: str
    repeated: bool = False


@dataclass(frozen=True)
class ExternalReservation:
    reservation_id: str


@dataclass(frozen=True)
class WorkItem:
    run_id: str
    client_id: str
    target: WorkTarget
    args: tuple[Any, ...]


class TokenBucket:
    """Small lock-external token bucket with exact rollback support."""

    def __init__(
        self,
        *,
        capacity: int,
        refill_per_second: float,
        clock: Callable[[], float] = time.monotonic,
    ):
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ValueError("token bucket capacity must be a positive integer")
        if (
            isinstance(refill_per_second, bool)
            or not isinstance(refill_per_second, (int, float))
            or not math.isfinite(refill_per_second)
            or refill_per_second <= 0
        ):
            raise ValueError("token bucket refill rate must be positive and finite")
        self.capacity = capacity
        self.refill_per_second = float(refill_per_second)
        self._clock = clock
        self._tokens = float(capacity)
        self._updated_at = clock()

    def _refill(self) -> None:
        now = self._clock()
        elapsed = max(0.0, now - self._updated_at)
        self._tokens = min(
            float(self.capacity), self._tokens + elapsed * self.refill_per_second
        )
        self._updated_at = now

    def consume(self, amount: float = 1.0) -> int | None:
        if not math.isfinite(amount) or amount <= 0 or amount > self.capacity:
            raise ValueError("token amount must be finite and within bucket capacity")
        self._refill()
        if self._tokens >= amount:
            self._tokens -= amount
            return None
        missing = amount - self._tokens
        return max(1, math.ceil(missing / self.refill_per_second))

    def refund(self, amount: float = 1.0) -> None:
        if not math.isfinite(amount) or amount <= 0:
            raise ValueError("refund amount must be positive and finite")
        self._refill()
        self._tokens = min(float(self.capacity), self._tokens + amount)


class FairWorkScheduler:
    """Bounded per-client round-robin queue over one managed worker runtime."""

    _RECOVERY_BURST = 2

    def __init__(
        self,
        *,
        store: JobStore,
        runtime: WorkerLauncher,
        max_active: int,
        max_pending: int,
        global_bucket_capacity: int,
        global_bucket_refill_per_second: float,
        per_client_bucket_capacity: int,
        per_client_bucket_refill_per_second: float,
        max_client_buckets: int = 4_096,
        clock: Callable[[], float] = time.monotonic,
    ):
        if isinstance(max_active, bool) or not isinstance(max_active, int) or max_active < 1:
            raise ValueError("max_active must be a positive integer")
        if isinstance(max_pending, bool) or not isinstance(max_pending, int) or max_pending < 0:
            raise ValueError("max_pending must be a non-negative integer")
        if (
            isinstance(max_client_buckets, bool)
            or not isinstance(max_client_buckets, int)
            or max_client_buckets < 1
        ):
            raise ValueError("max_client_buckets must be a positive integer")
        self.store = store
        self.runtime = runtime
        self.max_active = max_active
        self.max_pending = max_pending
        self.max_outstanding = max_active + max_pending
        self._global_bucket = TokenBucket(
            capacity=global_bucket_capacity,
            refill_per_second=global_bucket_refill_per_second,
            clock=clock,
        )
        self._per_client_capacity = per_client_bucket_capacity
        self._per_client_refill = per_client_bucket_refill_per_second
        self._max_client_buckets = max_client_buckets
        self._clock = clock
        self._client_buckets: OrderedDict[str, TokenBucket] = OrderedDict()
        # Serializes admission transactions without coupling potentially blocking
        # JobStore I/O to the lifecycle condition used by completion/shutdown.
        self._admission_lock = threading.Lock()
        self._condition = threading.Condition()
        self._queues: dict[str, deque[WorkItem]] = {}
        self._client_rotation: deque[str] = deque()
        self._request_ids: dict[tuple[str, str], tuple[str, str]] = {}
        self._active: set[str] = set()
        self._external_reservations: dict[str, str] = {}
        self._recovery_source: Iterator[WorkItem] | None = None
        self._recovery_streak = 0
        self._closing = False
        self._dispatcher = threading.Thread(
            name="lattice-api-admission-dispatcher",
            target=self._dispatch_loop,
            daemon=True,
        )
        self._dispatcher.start()

    @staticmethod
    def _validate_identity(value: str, *, label: str) -> str:
        if not is_canonical_job_id(value):
            raise ValueError(
                f"{label} must be a canonical printable string of at most 256 bytes"
            )
        return value

    def _client_bucket(self, client_id: str) -> TokenBucket:
        bucket = self._client_buckets.pop(client_id, None)
        if bucket is None:
            bucket = TokenBucket(
                capacity=self._per_client_capacity,
                refill_per_second=self._per_client_refill,
                clock=self._clock,
            )
        self._client_buckets[client_id] = bucket
        while len(self._client_buckets) > self._max_client_buckets:
            self._client_buckets.popitem(last=False)
        return bucket

    def _consume_rate_tokens(self, client_id: str) -> None:
        global_retry = self._global_bucket.consume()
        if global_retry is not None:
            raise AdmissionError(
                429,
                "rate_limited",
                "submission rate limit exceeded",
                global_retry,
            )
        client_bucket = self._client_bucket(client_id)
        client_retry = client_bucket.consume()
        if client_retry is not None:
            self._global_bucket.refund()
            raise AdmissionError(
                429,
                "rate_limited",
                "submission rate limit exceeded",
                client_retry,
            )

    def _refund_rate_tokens(self, client_id: str) -> None:
        self._global_bucket.refund()
        bucket = self._client_buckets.get(client_id)
        if bucket is not None:
            bucket.refund()

    def submit(
        self,
        *,
        run_id: str,
        client_id: str,
        record: dict[str, Any],
        target: WorkTarget,
        args: tuple[Any, ...] = (),
        synchronous: bool = False,
        request_id: str | None = None,
        request_fingerprint: str | None = None,
    ) -> Submission:
        """Admit, durably register, and schedule one item atomically enough to roll back."""

        run_id = self._validate_identity(run_id, label="run_id")
        client_id = self._validate_identity(client_id, label="client_id")
        if request_id is not None:
            request_id = self._validate_identity(request_id, label="request_id")
            if (
                not isinstance(request_fingerprint, str)
                or len(request_fingerprint) != 64
                or any(character not in "0123456789abcdef" for character in request_fingerprint)
            ):
                raise ValueError("request_fingerprint must be a lowercase SHA-256 digest")
        elif request_fingerprint is not None:
            raise ValueError("request_fingerprint requires request_id")
        if not callable(target):
            raise TypeError("work target must be callable")
        item = WorkItem(run_id=run_id, client_id=client_id, target=target, args=args)
        execute_inline = False
        launch_immediately = False
        request_key = (client_id, request_id) if request_id is not None else None
        token_consumed = False
        active_reserved = False
        persisted = False

        # Submission transactions are serialized, but the lifecycle condition is
        # released for every cross-process JobStore read/write. Completion,
        # health snapshots, cancellation, and shutdown therefore remain live
        # while another process holds the mutation lock.
        with self._admission_lock:
            with self._condition:
                if self._closing:
                    raise AdmissionError(
                        503,
                        "service_unavailable",
                        "service is shutting down",
                        1,
                    )
                if request_key is not None and request_key in self._request_ids:
                    prior_run, prior_fingerprint = self._request_ids[request_key]
                    if prior_fingerprint != request_fingerprint:
                        raise IdempotencyConflict()
                    return Submission(prior_run, repeated=True)

            if request_key is not None:
                durable_matches = [
                    record
                    for record in self.store.all_records()
                    if record.get("submission_client") == client_id
                    and record.get("request_id") == request_id
                ]
                if len(durable_matches) > 1:
                    raise JobStoreError("durable request ID is ambiguous")
                if durable_matches:
                    prior = durable_matches[0]
                    prior_fingerprint = prior.get("request_fingerprint")
                    if prior_fingerprint != request_fingerprint:
                        raise IdempotencyConflict()
                    with self._condition:
                        if self._closing:
                            raise AdmissionError(
                                503,
                                "service_unavailable",
                                "service is shutting down",
                                1,
                            )
                        self._request_ids[request_key] = (
                            prior["id"],
                            prior_fingerprint,
                        )
                    return Submission(prior["id"], repeated=True)

            try:
                with self._condition:
                    if self._closing:
                        raise AdmissionError(
                            503,
                            "service_unavailable",
                            "service is shutting down",
                            1,
                        )
                    self._consume_rate_tokens(client_id)
                    token_consumed = True

                durable_outstanding = self.store.outstanding_count()

                with self._condition:
                    if self._closing:
                        raise AdmissionError(
                            503,
                            "service_unavailable",
                            "service is shutting down",
                            1,
                        )
                    pending = self._pending_count_locked()
                    if (
                        durable_outstanding + len(self._external_reservations)
                        >= self.max_outstanding
                    ):
                        raise AdmissionError(
                            503,
                            "capacity_exhausted",
                            "work capacity is temporarily exhausted",
                            1,
                        )
                    if synchronous:
                        if len(self._active) >= self.max_active or pending:
                            raise AdmissionError(
                                503,
                                "capacity_exhausted",
                                "work capacity is temporarily exhausted",
                                1,
                            )
                        execute_inline = True
                        active_reserved = True
                        self._active.add(run_id)
                    elif len(self._active) < self.max_active and pending == 0:
                        launch_immediately = True
                        active_reserved = True
                        self._active.add(run_id)
                    elif pending >= self.max_pending:
                        raise AdmissionError(
                            503,
                            "capacity_exhausted",
                            "work capacity is temporarily exhausted",
                            1,
                        )

                stored = dict(record)
                stored.update(
                    {
                        "id": run_id,
                        "status": "queued",
                        "submission_client": client_id,
                    }
                )
                if request_id is not None:
                    stored["request_id"] = request_id
                    stored["request_fingerprint"] = request_fingerprint
                self.store.put(run_id, stored)
                persisted = True

                with self._condition:
                    if self._closing:
                        raise AdmissionError(
                            503,
                            "service_unavailable",
                            "service is shutting down",
                            1,
                        )
                    if request_key is not None:
                        assert request_fingerprint is not None
                        self._request_ids[request_key] = (
                            run_id,
                            request_fingerprint,
                        )
                    if not execute_inline and not launch_immediately:
                        queue = self._queues.get(client_id)
                        if queue is None:
                            queue = deque()
                            self._queues[client_id] = queue
                            self._client_rotation.append(client_id)
                        queue.append(item)
                    else:
                        self._note_normal_launch_locked()
                    token_consumed = False
                    self._condition.notify_all()
            except BaseException:
                with self._condition:
                    if active_reserved:
                        self._active.discard(run_id)
                    if token_consumed:
                        self._refund_rate_tokens(client_id)
                        token_consumed = False
                    self._condition.notify_all()
                if persisted:
                    try:
                        self.store.cancel_queued(
                            run_id,
                            reason="submission rolled back before scheduling",
                        )
                    except Exception as rollback_error:
                        raise JobStoreError(
                            "submission rollback could not be persisted"
                        ) from rollback_error
                raise

        if execute_inline:
            try:
                self.runtime.launch(
                    run_id,
                    target,
                    *args,
                    synchronous=True,
                )
            except Exception as exc:
                self._mark_launch_failure(run_id, exc)
                raise
            finally:
                with self._condition:
                    self._active.discard(run_id)
                    self._condition.notify_all()
                self._pump_recovery()
        elif launch_immediately:
            try:
                self.runtime.launch(
                    run_id,
                    target,
                    *args,
                    on_complete=self._worker_completed,
                )
            except Exception as exc:
                self._mark_launch_failure(run_id, exc)
                self._worker_completed(run_id)
            else:
                self._pump_recovery()
        return Submission(run_id)

    def reserve_external(
        self, *, reservation_id: str, client_id: str
    ) -> ExternalReservation:
        """Reserve one active slot for an injected coordinator-owned lifetime."""

        reservation_id = self._validate_identity(
            reservation_id, label="reservation_id"
        )
        client_id = self._validate_identity(client_id, label="client_id")
        active_key = f"external:{reservation_id}"
        token_consumed = False
        with self._admission_lock:
            try:
                with self._condition:
                    if self._closing:
                        raise AdmissionError(
                            503,
                            "service_unavailable",
                            "service is shutting down",
                            1,
                        )
                    if reservation_id in self._external_reservations:
                        return ExternalReservation(reservation_id)
                    self._consume_rate_tokens(client_id)
                    token_consumed = True

                durable_outstanding = self.store.outstanding_count()

                with self._condition:
                    if self._closing:
                        raise AdmissionError(
                            503,
                            "service_unavailable",
                            "service is shutting down",
                            1,
                        )
                    if (
                        len(self._active) >= self.max_active
                        or self._pending_count_locked() > 0
                        or durable_outstanding + len(self._external_reservations)
                        >= self.max_outstanding
                    ):
                        raise AdmissionError(
                            503,
                            "capacity_exhausted",
                            "work capacity is temporarily exhausted",
                            1,
                        )
                    self._external_reservations[reservation_id] = client_id
                    self._active.add(active_key)
                    self._note_normal_launch_locked()
                    token_consumed = False
            except BaseException:
                with self._condition:
                    if token_consumed:
                        self._refund_rate_tokens(client_id)
                    self._condition.notify_all()
                raise
        self._pump_recovery()
        return ExternalReservation(reservation_id)

    def release_external(
        self,
        reservation: ExternalReservation | str,
        *,
        refund_rate: bool = False,
    ) -> bool:
        reservation_id = (
            reservation.reservation_id
            if isinstance(reservation, ExternalReservation)
            else reservation
        )
        reservation_id = self._validate_identity(
            reservation_id, label="reservation_id"
        )
        released = False
        with self._condition:
            client_id = self._external_reservations.pop(reservation_id, None)
            if client_id is None:
                return False
            self._active.discard(f"external:{reservation_id}")
            if refund_rate:
                self._refund_rate_tokens(client_id)
            self._condition.notify_all()
            released = True
        if released:
            self._pump_recovery()
        return released

    def enqueue_recovery(
        self,
        *,
        run_id: str,
        target: WorkTarget,
        args: tuple[Any, ...] = (),
    ) -> None:
        """Put one already-durable recovery ahead of new client submissions."""

        item = WorkItem(
            run_id=self._validate_identity(run_id, label="run_id"),
            client_id="__recovery__",
            target=target,
            args=args,
        )
        with self._condition:
            if self._closing:
                return
            if self._pending_count_locked() >= self.max_pending:
                raise AdmissionError(
                    503,
                    "capacity_exhausted",
                    "work capacity is temporarily exhausted",
                    1,
                )
            queue = self._queues.get(item.client_id)
            if queue is None:
                queue = deque()
                self._queues[item.client_id] = queue
                self._client_rotation.appendleft(item.client_id)
            queue.append(item)
            self._condition.notify_all()

    def start_recovery(
        self,
        *,
        run_ids: Iterable[str],
        target: WorkTarget,
        args_for_run: Callable[[str], tuple[Any, ...]],
    ) -> None:
        """Drain durable recovery IDs through active slots without a memory queue.

        The source may describe more historical outstanding work than the
        current runtime capacity. Only ``max_active`` recovery items are ever
        materialized as scheduled work; completion pulls the next durable ID.
        """

        if not callable(target) or not callable(args_for_run):
            raise TypeError("recovery target and argument factory must be callable")

        def items() -> Iterator[WorkItem]:
            seen: set[str] = set()
            for candidate in run_ids:
                run_id = self._validate_identity(candidate, label="run_id")
                if run_id in seen:
                    continue
                seen.add(run_id)
                args = args_for_run(run_id)
                if not isinstance(args, tuple):
                    raise TypeError("recovery arguments must be a tuple")
                yield WorkItem(
                    run_id=run_id,
                    client_id="__recovery__",
                    target=target,
                    args=args,
                )

        with self._condition:
            if self._closing:
                return
            if self._recovery_source is not None:
                raise RuntimeError("a durable recovery source is already active")
            self._recovery_source = iter(items())
        self._pump_recovery()

    def _pump_recovery(self) -> None:
        """Fill free slots while yielding after a bounded recovery burst."""

        while True:
            with self._condition:
                if (
                    self._closing
                    or self._recovery_source is None
                    or len(self._active) >= self.max_active
                ):
                    return
                if not self._recovery_turn_locked():
                    self._condition.notify_all()
                    return
                try:
                    item = next(self._recovery_source)
                except StopIteration:
                    self._recovery_source = None
                    self._condition.notify_all()
                    return
                except BaseException:
                    # The source and its argument factory are injected
                    # integration seams.  Any failure ends this source so one
                    # bad iterator cannot permanently poison later recovery.
                    self._recovery_source = None
                    self._condition.notify_all()
                    raise
                if item.run_id in self._active:
                    continue
                self._active.add(item.run_id)
                self._note_recovery_launch_locked()
            try:
                self.runtime.launch(
                    item.run_id,
                    item.target,
                    *item.args,
                    on_complete=self._worker_completed,
                )
            except Exception as exc:
                self._mark_launch_failure(item.run_id, exc)
                with self._condition:
                    self._active.discard(item.run_id)
                    self._condition.notify_all()

    def _pending_count_locked(self) -> int:
        return sum(len(queue) for queue in self._queues.values())

    def _normal_pending_count_locked(self) -> int:
        return sum(
            len(queue)
            for client_id, queue in self._queues.items()
            if client_id != "__recovery__"
        )

    def _recovery_turn_locked(self) -> bool:
        return (
            self._normal_pending_count_locked() == 0
            or self._recovery_streak < self._RECOVERY_BURST
        )

    def _note_recovery_launch_locked(self) -> None:
        if self._normal_pending_count_locked() > 0:
            self._recovery_streak += 1
        else:
            self._recovery_streak = 0

    def _note_normal_launch_locked(self) -> None:
        self._recovery_streak = 0

    def _pop_recovery_locked(self) -> WorkItem | None:
        recovery = self._queues.get("__recovery__")
        if not recovery:
            return None
        item = recovery.popleft()
        if not recovery:
            del self._queues["__recovery__"]
            try:
                self._client_rotation.remove("__recovery__")
            except ValueError:
                pass
        self._note_recovery_launch_locked()
        return item

    def _next_item_locked(self) -> WorkItem | None:
        if self._recovery_turn_locked():
            recovery_item = self._pop_recovery_locked()
            if recovery_item is not None:
                return recovery_item
        for _ in range(len(self._client_rotation)):
            client_id = self._client_rotation.popleft()
            if client_id == "__recovery__":
                self._client_rotation.append(client_id)
                continue
            queue = self._queues.get(client_id)
            if not queue:
                self._queues.pop(client_id, None)
                continue
            item = queue.popleft()
            if queue:
                self._client_rotation.append(client_id)
            else:
                self._queues.pop(client_id, None)
            self._note_normal_launch_locked()
            return item
        return self._pop_recovery_locked()

    def _dispatch_loop(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(
                    lambda: self._closing
                    or (
                        len(self._active) < self.max_active
                        and self._pending_count_locked() > 0
                    )
                )
                if self._closing:
                    return
                item = self._next_item_locked()
                if item is None:
                    continue
                self._active.add(item.run_id)
            try:
                self.runtime.launch(
                    item.run_id,
                    item.target,
                    *item.args,
                    on_complete=self._worker_completed,
                )
            except Exception as exc:
                self._mark_launch_failure(item.run_id, exc)
                self._worker_completed(item.run_id)
            else:
                self._pump_recovery()

    def _mark_launch_failure(self, run_id: str, exc: Exception) -> None:
        reason = f"worker launch failed: {type(exc).__name__}"
        current = self.store.get(run_id)
        if current is None or current.get("status") in {"error", "canceled"}:
            return
        if current.get("worker_active"):
            return
        try:
            self.store.admin_update(
                run_id,
                reason="worker launch failed before an active lease survived",
                status="error",
                error=reason,
            )
        except JobStoreError:
            return

    def _worker_completed(self, run_id: str) -> None:
        with self._condition:
            self._active.discard(run_id)
            recovery_pending = self._recovery_source is not None and not self._closing
        if recovery_pending:
            self._pump_recovery()
        with self._condition:
            self._condition.notify_all()

    def cancel(self, run_id: str, *, reason: str) -> bool:
        run_id = self._validate_identity(run_id, label="run_id")
        removed: tuple[str, WorkItem] | None = None
        with self._condition:
            for client_id, queue in tuple(self._queues.items()):
                matching = next((item for item in queue if item.run_id == run_id), None)
                retained = deque(item for item in queue if item.run_id != run_id)
                if len(retained) == len(queue):
                    continue
                assert matching is not None
                if retained:
                    self._queues[client_id] = retained
                else:
                    del self._queues[client_id]
                    try:
                        self._client_rotation.remove(client_id)
                    except ValueError:
                        pass
                removed = (client_id, matching)
                self._condition.notify_all()
                break
            active = run_id in self._active
        if removed is not None:
            try:
                return self.store.cancel_queued(run_id, reason=reason)
            except Exception:
                client_id, item = removed
                with self._condition:
                    if not self._closing:
                        queue = self._queues.get(client_id)
                        if queue is None:
                            queue = deque()
                            self._queues[client_id] = queue
                            self._client_rotation.appendleft(client_id)
                        queue.appendleft(item)
                        self._condition.notify_all()
                raise
        return self.runtime.cancel(run_id, reason=reason) if active else False

    def shutdown(
        self, *, deadline_s: float, cooperative_grace_s: float
    ) -> None:
        """Stop admissions, cancel queued items, then bound active tree shutdown."""

        started = time.monotonic()
        deadline = started + max(0.0, deadline_s)

        with self._condition:
            if not self._closing:
                self._closing = True
                self._recovery_source = None
                self._queues.clear()
                self._client_rotation.clear()
                self._recovery_streak = 0
                self._condition.notify_all()
            external = tuple(self._external_reservations)
        cancellation_error: Exception | None = None
        # Preserve a hard-stop budget for managed process trees. A wedged
        # cross-process store lock must not postpone their termination.
        worker_reserve = max(0.05, min(0.1, deadline_s / 4))
        cancellation_deadline = max(started, deadline - worker_reserve)
        # One atomic store mutation covers every durable queued record, including
        # a submission that raced with shutdown. A blocked first run ID therefore
        # cannot consume the budget and prevent later IDs from being queued for
        # cancellation.
        completed, error = self._bounded_shutdown_call(
            lambda: self.store.cancel_all_queued(
                reason="API shutdown canceled queued work"
            ),
            timeout_s=max(0.0, cancellation_deadline - time.monotonic()),
        )
        if completed and error is not None:
            cancellation_error = error
        for reservation_id in external:
            self.release_external(reservation_id)
        runtime_deadline = max(0.05, deadline - time.monotonic())
        self.runtime.shutdown(
            deadline_s=runtime_deadline,
            cooperative_grace_s=min(cooperative_grace_s, runtime_deadline),
        )
        self._dispatcher.join(timeout=max(0.0, deadline - time.monotonic()))
        if not completed or self._dispatcher.is_alive():
            raise RuntimeError("scheduler shutdown could not complete within its deadline")
        if cancellation_error is not None:
            raise RuntimeError("scheduler shutdown could not complete") from cancellation_error

    @staticmethod
    def _bounded_shutdown_call(
        callback: Callable[[], object],
        *,
        timeout_s: float,
    ) -> tuple[bool, Exception | None]:
        """Run a possibly lock-blocked store transition on a daemon thread."""

        finished = threading.Event()
        outcome: list[Exception | None] = []

        def invoke() -> None:
            try:
                callback()
            except Exception as exc:
                outcome.append(exc)
            else:
                outcome.append(None)
            finally:
                finished.set()

        threading.Thread(
            target=invoke,
            name="lattice-api-shutdown-store-transition",
            daemon=True,
        ).start()
        completed = finished.wait(timeout=max(0.0, timeout_s))
        return completed, outcome[0] if completed else None

    def snapshot(self) -> dict[str, Any]:
        with self._condition:
            return {
                "active": tuple(sorted(self._active)),
                "active_count": len(self._active),
                "pending_count": self._pending_count_locked(),
                "recovery_source_active": self._recovery_source is not None,
                "closing": self._closing,
            }
