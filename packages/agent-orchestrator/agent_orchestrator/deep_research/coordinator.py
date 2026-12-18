"""Durable bounded coordinator for the additive ``lattice.research/v1`` lane.

The coordinator is deliberately provider-neutral.  An injected ``WorkerExecutor``
owns search, document, and model integrations; this module owns permissions,
budgets, durable intent, identity stamping, evidence admission, cancellation,
and replay.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .contracts import (
    PROTOCOL_ID,
    PROTOCOL_VERSION,
    BudgetVector,
    CitationRecord,
    ClaimStatus,
    ContractError,
    MessageDraft,
    MessageKind,
    PromptSuiteRef,
    PublicResearchEvent,
    ReportClaim,
    ReportDraft,
    ResearchBudget,
    ResearchCapabilities,
    ResearchEvent,
    ResearchMessage,
    ResearchMode,
    ResearchReport,
    ResearchRequest,
    ResearchRunProjection,
    ResearchServiceCapabilities,
    ResearchTask,
    RunStatus,
    SourceRecord,
    WorkerExecutor,
    WorkerResult,
    WorkerRole,
    sha256_json,
    sha256_text,
    validate_finite_deadline,
)
from .journal import (
    JournalCASMismatch,
    ResearchJournal,
    ResearchJournalCapacityError,
    ResearchJournalError,
    utc_now,
)
from .ledger import EvidenceAdmissionError, EvidenceLedger
from .prompt_suite import PromptSuite, load_prompt_suite


class ResearchCoordinatorError(RuntimeError):
    """A research run could not be safely read or advanced."""


class ResearchAuthorizationError(ResearchCoordinatorError):
    """The caller does not own the requested durable run."""


class ResearchRunConflict(ResearchCoordinatorError):
    """An idempotency key or execution lease conflicts with durable state."""


class ResearchBudgetExhausted(ResearchCoordinatorError):
    """A worst-case operation reservation does not fit the remaining budget."""


class ResearchStorageExhausted(ResearchCoordinatorError):
    """The bounded durable research journal cannot admit another write."""


class ResearchWorkerFailure(ResearchCoordinatorError):
    """A worker result failed closed after preserving prior admitted work."""


@dataclass(slots=True)
class _Operation:
    operation_id: str
    task: ResearchTask
    reservation: BudgetVector
    state: str = "reserved"


@dataclass(slots=True)
class _RunState:
    request: ResearchRequest
    principal_sha256: str
    prompt_suite: PromptSuiteRef
    capabilities: ResearchCapabilities
    status: RunStatus = RunStatus.CREATED
    reason_code: str | None = None
    epoch: int = 0
    sequence: int = 1
    latest_event_id: str = "revt-00000001"
    used: BudgetVector = field(default_factory=BudgetVector)
    reserved: BudgetVector = field(default_factory=BudgetVector)
    messages: list[ResearchMessage] = field(default_factory=list)
    messages_by_id: dict[str, ResearchMessage] = field(default_factory=dict)
    ledger: EvidenceLedger = field(default_factory=EvidenceLedger)
    report: ResearchReport | None = None
    operations: dict[str, _Operation] = field(default_factory=dict)
    task_count: int = 0
    worker_roles: list[WorkerRole] = field(default_factory=list)
    completed_stages: set[str] = field(default_factory=set)
    active_execution_id: str | None = None


@dataclass(slots=True)
class _ActiveExecution:
    epoch: int
    cancel: threading.Event = field(default_factory=threading.Event)
    quiescent: threading.Event = field(default_factory=threading.Event)


_ROLE_MESSAGE_KINDS: dict[WorkerRole, frozenset[MessageKind]] = {
    WorkerRole.STRATEGIST: frozenset(
        {MessageKind.QUERY_PROPOSED, MessageKind.GAP_IDENTIFIED}
    ),
    WorkerRole.SOURCE_SCOUT: frozenset(
        {
            MessageKind.QUERY_PROPOSED,
            MessageKind.SOURCE_FOUND,
            MessageKind.GAP_IDENTIFIED,
        }
    ),
    WorkerRole.DOCUMENT_ANALYST: frozenset(
        {
            MessageKind.DOCUMENT_READ,
            MessageKind.CLAIM_PROPOSED,
            MessageKind.CONFLICT_FOUND,
            MessageKind.GAP_IDENTIFIED,
        }
    ),
    WorkerRole.VERIFIER: frozenset(
        {
            MessageKind.CLAIM_REVIEWED,
            MessageKind.CLAIM_CHALLENGED,
            MessageKind.CONFLICT_FOUND,
            MessageKind.GAP_IDENTIFIED,
            MessageKind.FOLLOWUP_REQUESTED,
        }
    ),
    WorkerRole.SYNTHESIZER: frozenset(
        {MessageKind.REPORT_PROPOSED, MessageKind.GAP_IDENTIFIED}
    ),
}

_STATUS_FOR_ROLE = {
    WorkerRole.STRATEGIST: RunStatus.PLANNING,
    WorkerRole.SOURCE_SCOUT: RunStatus.RESEARCHING,
    WorkerRole.DOCUMENT_ANALYST: RunStatus.RESEARCHING,
    WorkerRole.VERIFIER: RunStatus.VERIFYING,
    WorkerRole.SYNTHESIZER: RunStatus.SYNTHESIZING,
}


def _prompt_ref(value: Mapping[str, Any]) -> PromptSuiteRef:
    raw = dict(value)
    raw["role_sha256"] = dict(raw["role_sha256"])
    return PromptSuiteRef(**raw)


def _task(value: Mapping[str, Any]) -> ResearchTask:
    raw = dict(value)
    raw["input_message_ids"] = tuple(raw["input_message_ids"])
    raw["reservation"] = BudgetVector.from_mapping(raw["reservation"])
    raw["prompt_suite"] = _prompt_ref(raw["prompt_suite"])
    return ResearchTask(**raw)


def _report(value: Mapping[str, Any]) -> ResearchReport:
    raw = dict(value)
    raw["prompt_suite"] = _prompt_ref(raw["prompt_suite"])
    for name in (
        "claim_ids",
        "citation_ids",
        "source_ids",
        "conflict_ids",
        "gap_ids",
        "limitation_codes",
    ):
        raw[name] = tuple(raw[name])
    raw["citations"] = tuple(CitationRecord(**item) for item in raw["citations"])
    raw["sources"] = tuple(SourceRecord(**item) for item in raw["sources"])
    return ResearchReport(**raw)


def _bounded_objective(value: str) -> str:
    encoded = value.encode("utf-8")[:4_096]
    return encoded.decode("utf-8", errors="ignore") or "Bounded research task"


def _unique_roles(values: Iterable[WorkerRole]) -> tuple[WorkerRole, ...]:
    return tuple(dict.fromkeys(values))


class DeepResearchCoordinator:
    """Coordinate one bounded team with durable intent and deterministic replay."""

    def __init__(
        self,
        root: str | Path,
        *,
        executor: WorkerExecutor,
        prompt_suite: PromptSuite | None = None,
        clock: Callable[[], str] | None = None,
        monotonic: Callable[[], float] | None = None,
    ) -> None:
        root_path = Path(root)
        if not root_path.is_absolute():
            raise ValueError("deep-research root must be absolute")
        self._clock = clock or utc_now
        self._monotonic = monotonic or time.monotonic
        self._journal = ResearchJournal(root_path / "runs", clock=self._clock)
        self._executor = executor
        capabilities = executor.capabilities()
        if not isinstance(capabilities, ResearchCapabilities):
            raise TypeError("worker executor capabilities violated the research contract")
        self._capabilities = capabilities
        self._prompts = prompt_suite or load_prompt_suite()
        self._active: dict[str, _ActiveExecution] = {}
        self._active_lock = threading.RLock()

    def capabilities(self) -> ResearchServiceCapabilities:
        worker = self._capabilities
        modes = {
            ResearchMode.QUICK_SEARCH.value: (
                worker.search_configured and worker.search_operational
            ),
            ResearchMode.DOCUMENT_READ.value: (
                worker.remote_document_fetch or worker.local_document_parse
            ),
            ResearchMode.LOCAL_ATTACHMENT.value: worker.local_document_parse,
            ResearchMode.DEEP_RESEARCH.value: all(
                (
                    worker.search_configured,
                    worker.search_operational,
                    worker.remote_document_fetch,
                    worker.external_model_configured,
                    worker.planner,
                    worker.verifier,
                    worker.synthesizer,
                )
            ),
        }
        return ResearchServiceCapabilities(
            protocol_id=PROTOCOL_ID,
            worker=worker,
            prompt_suite=self._prompts.reference,
            modes=modes,
            budget_ceilings=dict(ResearchBudget._CEILINGS),
        )

    def start(self, request: ResearchRequest, principal_id: str) -> ResearchRunProjection:
        if not isinstance(request, ResearchRequest):
            raise TypeError("request must be ResearchRequest")
        principal_sha256 = self._principal_hash(principal_id)
        run_id = self._run_id(request, principal_sha256)
        request_data = request.to_dict()
        request_sha256 = sha256_json(request_data)
        if self._journal.exists(run_id):
            state = self._load(run_id)
            self._authorize(state, principal_sha256)
            if sha256_json(state.request.to_dict()) != request_sha256:
                raise ResearchRunConflict(
                    "idempotency key was already used for a different request"
                )
            return self._projection(run_id, state)
        data = {
            "protocol_id": PROTOCOL_ID,
            "request": request_data,
            "request_sha256": request_sha256,
            "question_sha256": sha256_text(request.question),
            "principal_sha256": principal_sha256,
            "prompt_suite": self._prompts.reference.to_dict(),
            "capabilities": self._capabilities.to_dict(),
        }
        try:
            self._journal.create(run_id, data)
        except ResearchJournalCapacityError as exc:
            raise ResearchStorageExhausted(
                "research durable storage capacity is exhausted"
            ) from exc
        except ResearchJournalError as exc:
            if not self._journal.exists(run_id):
                raise ResearchCoordinatorError("research run could not be created") from exc
            state = self._load(run_id)
            self._authorize(state, principal_sha256)
            if sha256_json(state.request.to_dict()) != request_sha256:
                raise ResearchRunConflict(
                    "idempotency key was concurrently used for another request"
                ) from exc
        return self.get_run(run_id, principal_id)

    def execute(self, run_id: str, principal_id: str) -> ResearchRunProjection:
        principal_sha256 = self._principal_hash(principal_id)
        state = self._load_authorized(run_id, principal_sha256)
        if state.status.terminal:
            return self._projection(run_id, state)
        if state.status == RunStatus.INTERRUPTED:
            raise ResearchRunConflict("interrupted research must be resumed explicitly")
        run_deadline = validate_finite_deadline(
            self._monotonic() + state.request.budget.wall_seconds
        )
        active = _ActiveExecution(epoch=state.epoch)
        with self._active_lock:
            if run_id in self._active:
                raise ResearchRunConflict("research run is already executing locally")
            self._active[run_id] = active
        try:
            execution_id = self._claim_execution(run_id, state)
        except Exception:
            with self._active_lock:
                self._active.pop(run_id, None)
            raise
        try:
            reason = self._preflight(state.request)
            if reason is not None:
                self._publish_automatic_report(
                    run_id,
                    state.epoch,
                    limitation_codes=("capability_unavailable",),
                )
                self._finish(run_id, state.epoch, RunStatus.UNAVAILABLE, reason)
                return self.get_run(run_id, principal_id)
            if any(
                operation.state == "indeterminate"
                for operation in state.operations.values()
            ):
                self._publish_automatic_report(
                    run_id,
                    state.epoch,
                    limitation_codes=("indeterminate_operation",),
                )
                self._finish(
                    run_id,
                    state.epoch,
                    RunStatus.PARTIAL,
                    "indeterminate_operation",
                )
                return self.get_run(run_id, principal_id)
            self._execute_plan(run_id, state.epoch, active, run_deadline)
            current = self._load_authorized(run_id, principal_sha256)
            if current.status == RunStatus.CANCELING or active.cancel.is_set():
                self._publish_automatic_report(run_id, current.epoch)
                self._finish(run_id, current.epoch, RunStatus.CANCELED, "canceled_by_owner")
            elif not current.status.terminal:
                if current.report is None:
                    if current.request.mode == ResearchMode.DEEP_RESEARCH:
                        raise ResearchWorkerFailure(
                            "synthesizer did not produce a validated report"
                        )
                    self._publish_automatic_report(run_id, current.epoch)
                self._finish(run_id, current.epoch, RunStatus.COMPLETED, None)
        except ResearchBudgetExhausted:
            current = self._load(run_id)
            if not current.status.terminal:
                self._publish_automatic_report(
                    run_id,
                    current.epoch,
                    limitation_codes=("budget_exhausted",),
                )
                self._finish(
                    run_id,
                    current.epoch,
                    RunStatus.PARTIAL,
                    "budget_exhausted",
                )
        except (ContractError, EvidenceAdmissionError, ResearchWorkerFailure):
            current = self._load(run_id)
            if not current.status.terminal:
                status = (
                    RunStatus.PARTIAL
                    if current.ledger.sources
                    or current.ledger.documents
                    or current.ledger.evidence
                    else RunStatus.FAILED
                )
                self._publish_automatic_report(
                    run_id,
                    current.epoch,
                    limitation_codes=("worker_failed",),
                )
                self._finish(run_id, current.epoch, status, "worker_contract_failed")
        finally:
            try:
                current = self._load(run_id)
                if (
                    not current.status.terminal
                    and current.active_execution_id == execution_id
                ):
                    try:
                        self._append(
                            run_id,
                            current.epoch,
                            "execution_released",
                            {"execution_id": execution_id},
                        )
                    except (JournalCASMismatch, ResearchJournalError):
                        pass
            finally:
                # Cleanup must not depend on journal readability.  Otherwise an
                # exceptional replay can leave a phantom local execution that
                # can neither be canceled nor recovered by the service manager.
                active.quiescent.set()
                with self._active_lock:
                    self._active.pop(run_id, None)
        return self.get_run(run_id, principal_id)

    def get_run(self, run_id: str, principal_id: str) -> ResearchRunProjection:
        principal_sha256 = self._principal_hash(principal_id)
        state = self._load_authorized(run_id, principal_sha256)
        return self._projection(run_id, state)

    def list_public_events(
        self,
        run_id: str,
        principal_id: str,
        *,
        after_sequence: int = 0,
    ) -> tuple[PublicResearchEvent, ...]:
        principal_sha256 = self._principal_hash(principal_id)
        state = self._load_authorized(run_id, principal_sha256)
        del state
        events = self._journal.replay(run_id, after_sequence=after_sequence)
        return tuple(self._public_event(event) for event in events)

    def cancel(
        self,
        run_id: str,
        principal_id: str,
        *,
        timeout_seconds: float = 5.0,
    ) -> ResearchRunProjection:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not 0 <= timeout_seconds <= 30
        ):
            raise ValueError("cancellation timeout must be within 0..30 seconds")
        principal_sha256 = self._principal_hash(principal_id)
        state = self._load_authorized(run_id, principal_sha256)
        if state.status.terminal:
            return self._projection(run_id, state)
        if state.status != RunStatus.CANCELING:
            self._append(
                run_id,
                state.epoch,
                "status_changed",
                {"status": RunStatus.CANCELING.value, "reason_code": "owner_requested"},
            )
        with self._active_lock:
            active = self._active.get(run_id)
            if active is not None:
                active.cancel.set()
        quiesced = active is not None and active.quiescent.wait(float(timeout_seconds))
        current = self._load_authorized(run_id, principal_sha256)
        if current.status.terminal:
            return self._projection(run_id, current)
        if quiesced:
            self._publish_automatic_report(run_id, current.epoch)
            self._finish(run_id, current.epoch, RunStatus.CANCELED, "canceled_by_owner")
            return self.get_run(run_id, principal_id)
        self._consume_dangling_operations(
            run_id,
            current,
            reason_code="cancellation_timeout",
            include_reserved=True,
        )
        current = self._load(run_id)
        self._finish(
            run_id,
            current.epoch,
            RunStatus.FAILED,
            "cancellation_failed",
        )
        return self.get_run(run_id, principal_id)

    def cancel_unstarted(
        self,
        run_id: str,
        principal_id: str,
    ) -> ResearchRunProjection:
        """Cancel a durably created or interrupted run before worker dispatch.

        The service manager uses this only after it has successfully canceled a
        queued executor future, or when dispatch fails after durable creation.
        It deliberately refuses to race a claimed/local execution.
        """

        principal_sha256 = self._principal_hash(principal_id)
        state = self._load_authorized(run_id, principal_sha256)
        if state.status.terminal:
            return self._projection(run_id, state)
        with self._active_lock:
            locally_active = run_id in self._active
        if locally_active or state.active_execution_id is not None:
            raise ResearchRunConflict("started research requires cooperative cancellation")
        if state.status not in {RunStatus.CREATED, RunStatus.INTERRUPTED}:
            raise ResearchRunConflict("research is not awaiting worker dispatch")
        self._publish_automatic_report(
            run_id,
            state.epoch,
            limitation_codes=("capability_unavailable",),
        )
        self._finish(
            run_id,
            state.epoch,
            RunStatus.CANCELED,
            "canceled_before_dispatch",
        )
        return self.get_run(run_id, principal_id)

    def recover_run(
        self,
        run_id: str,
        principal_id: str,
    ) -> ResearchRunProjection:
        """Fence one unexpectedly escaped local execution as interrupted."""

        principal_sha256 = self._principal_hash(principal_id)
        state = self._load_authorized(run_id, principal_sha256)
        if state.status.terminal or state.status == RunStatus.INTERRUPTED:
            return self._projection(run_id, state)
        with self._active_lock:
            if run_id in self._active:
                raise ResearchRunConflict("locally active research cannot be recovered")
        if state.status == RunStatus.CANCELING:
            self._consume_dangling_operations(
                run_id,
                state,
                reason_code="cancellation_recovery",
                include_reserved=True,
            )
            current = self._load(run_id)
            self._finish(
                run_id,
                current.epoch,
                RunStatus.FAILED,
                "cancellation_failed",
            )
            return self.get_run(run_id, principal_id)
        if state.active_execution_id is not None:
            self._consume_dangling_operations(
                run_id,
                state,
                reason_code="executor_failure",
                include_reserved=False,
            )
            state = self._load(run_id)
        self._append(
            run_id,
            state.epoch,
            "run_interrupted",
            {"reason_code": "executor_failure"},
        )
        return self.get_run(run_id, principal_id)

    def recover_active(self) -> tuple[ResearchRunProjection, ...]:
        recovered: list[ResearchRunProjection] = []
        with self._active_lock:
            locally_active = set(self._active)
        for run_id in self._journal.list_run_ids():
            if run_id in locally_active:
                continue
            state = self._load(run_id)
            if state.status.terminal or state.status == RunStatus.INTERRUPTED:
                continue
            if state.active_execution_id is None:
                if state.status == RunStatus.CANCELING:
                    self._finish(
                        run_id,
                        state.epoch,
                        RunStatus.FAILED,
                        "cancellation_failed",
                    )
                else:
                    self._append(
                        run_id,
                        state.epoch,
                        "run_interrupted",
                        {"reason_code": "dispatch_recovery"},
                    )
                recovered.append(self._projection(run_id, self._load(run_id)))
                continue
            if state.status == RunStatus.CANCELING:
                self._consume_dangling_operations(
                    run_id,
                    state,
                    reason_code="cancellation_recovery",
                    include_reserved=True,
                )
                current = self._load(run_id)
                self._finish(
                    run_id,
                    current.epoch,
                    RunStatus.FAILED,
                    "cancellation_failed",
                )
            else:
                self._consume_dangling_operations(
                    run_id,
                    state,
                    reason_code="process_recovery",
                    include_reserved=False,
                )
                current = self._load(run_id)
                self._append(
                    run_id,
                    current.epoch,
                    "run_interrupted",
                    {"reason_code": "process_recovery"},
                )
            recovered.append(self._projection(run_id, self._load(run_id)))
        return tuple(recovered)

    def resume(self, run_id: str, principal_id: str) -> ResearchRunProjection:
        principal_sha256 = self._principal_hash(principal_id)
        state = self._load_authorized(run_id, principal_sha256)
        if state.status != RunStatus.INTERRUPTED:
            raise ResearchRunConflict("only interrupted research can be resumed")
        if state.prompt_suite != self._prompts.reference:
            raise ResearchRunConflict("research prompt suite changed; resume is fenced")
        self._journal.append(
            run_id,
            "run_resumed",
            {"from_epoch": state.epoch, "prompt_suite": state.prompt_suite.to_dict()},
            expected_epoch=state.epoch,
            expected_sequence=state.sequence,
            next_epoch=state.epoch + 1,
        )
        return self.execute(run_id, principal_id)

    def report(self, run_id: str, principal_id: str) -> ResearchReport | None:
        state = self._load_authorized(run_id, self._principal_hash(principal_id))
        return state.report

    def document_metadata(
        self, run_id: str, principal_id: str
    ) -> tuple[dict[str, Any], ...]:
        state = self._load_authorized(run_id, self._principal_hash(principal_id))
        return state.ledger.document_metadata()

    def citation_metadata(
        self, run_id: str, principal_id: str
    ) -> tuple[dict[str, Any], ...]:
        state = self._load_authorized(run_id, self._principal_hash(principal_id))
        return state.ledger.citation_metadata()

    def _execute_plan(
        self,
        run_id: str,
        epoch: int,
        active: _ActiveExecution,
        deadline: float,
    ) -> None:
        request = self._load(run_id).request
        if request.mode == ResearchMode.QUICK_SEARCH:
            self._perform_stage(
                run_id,
                epoch,
                active,
                "quick_scout",
                WorkerRole.SOURCE_SCOUT,
                0,
                (),
                deadline,
            )
            return
        if request.mode in {ResearchMode.DOCUMENT_READ, ResearchMode.LOCAL_ATTACHMENT}:
            self._perform_stage(
                run_id,
                epoch,
                active,
                "document_read",
                WorkerRole.DOCUMENT_ANALYST,
                0,
                (),
                deadline,
            )
            return

        stages = (
            ("strategy", WorkerRole.STRATEGIST, 0, None),
            ("scout_initial", WorkerRole.SOURCE_SCOUT, 1, "strategy"),
            ("analyst_initial", WorkerRole.DOCUMENT_ANALYST, 1, "scout_initial"),
            ("verifier_initial", WorkerRole.VERIFIER, 1, "analyst_initial"),
        )
        for stage, role, depth, upstream in stages:
            inputs = self._stage_message_ids(run_id, upstream) if upstream else ()
            self._perform_stage(
                run_id, epoch, active, stage, role, depth, inputs, deadline
            )
        current = self._load(run_id)
        followups = [
            message
            for message in current.messages
            if message.kind == MessageKind.FOLLOWUP_REQUESTED
            and message.task_id.startswith("task-")
        ]
        if followups and current.request.budget.max_followups > 0:
            self._perform_stage(
                run_id,
                epoch,
                active,
                "scout_followup",
                WorkerRole.SOURCE_SCOUT,
                2,
                tuple(message.message_id for message in followups[-1:]),
                deadline,
            )
            self._perform_stage(
                run_id,
                epoch,
                active,
                "analyst_followup",
                WorkerRole.DOCUMENT_ANALYST,
                2,
                self._stage_message_ids(run_id, "scout_followup"),
                deadline,
            )
            self._perform_stage(
                run_id,
                epoch,
                active,
                "verifier_followup",
                WorkerRole.VERIFIER,
                2,
                self._stage_message_ids(run_id, "analyst_followup"),
                deadline,
            )
        current = self._load(run_id)
        synth_inputs = tuple(message.message_id for message in current.messages[-128:])
        self._perform_stage(
            run_id,
            epoch,
            active,
            "synthesis",
            WorkerRole.SYNTHESIZER,
            1,
            synth_inputs,
            deadline,
        )
        current = self._load(run_id)
        proposals = [
            ReportDraft.from_mapping(message.payload["report"])
            for message in current.messages
            if message.kind == MessageKind.REPORT_PROPOSED
            and message.task_id in {
                operation.task.task_id
                for operation in current.operations.values()
                if operation.task.stage == "synthesis"
            }
        ]
        if len(proposals) != 1:
            raise ResearchWorkerFailure("synthesizer must emit exactly one report proposal")
        report = current.ledger.validate_report(
            run_id=run_id,
            prompt_suite=current.prompt_suite,
            draft=proposals[0],
        )
        self._append(
            run_id,
            epoch,
            "report_published",
            {"report": report.to_dict()},
        )

    def _perform_stage(
        self,
        run_id: str,
        epoch: int,
        active: _ActiveExecution,
        stage: str,
        role: WorkerRole,
        depth: int,
        input_message_ids: tuple[str, ...],
        deadline: float,
    ) -> None:
        state = self._load(run_id)
        if stage in state.completed_stages:
            return
        if state.epoch != epoch:
            raise ResearchRunConflict("research epoch changed during execution")
        if state.status == RunStatus.CANCELING or active.cancel.is_set():
            return
        if self._monotonic() >= deadline:
            raise ResearchBudgetExhausted("research wall-time budget is exhausted")
        if state.task_count >= state.request.budget.max_tasks:
            raise ResearchBudgetExhausted("research task budget is exhausted")
        status = _STATUS_FOR_ROLE[role]
        if state.status != status:
            self._append(
                run_id,
                epoch,
                "status_changed",
                {"status": status.value, "reason_code": None},
            )
            state = self._load(run_id)
        reservation = self._reservation_for(state, stage, role)
        if not (state.used + state.reserved + reservation).within(
            state.request.budget.limits
        ):
            raise ResearchBudgetExhausted("research operation cannot be fully reserved")
        if depth > state.request.budget.max_task_depth:
            raise ResearchBudgetExhausted("research task depth budget is exhausted")
        unknown = set(input_message_ids) - set(state.messages_by_id)
        if unknown:
            raise ResearchWorkerFailure("task references unknown upstream messages")
        ordinal = state.task_count + 1
        task_id = f"task-e{epoch:02d}-{ordinal:03d}"
        operation_id = f"operation-e{epoch:02d}-{ordinal:03d}"
        task = ResearchTask(
            task_id=task_id,
            run_id=run_id,
            epoch=epoch,
            stage=stage,
            role=role,
            worker_id=f"worker-{role.value}",
            objective=_bounded_objective(state.request.question),
            depth=depth,
            input_message_ids=input_message_ids,
            reservation=reservation,
            prompt_suite=state.prompt_suite,
        )
        self._append(
            run_id,
            epoch,
            "task_assigned",
            {"operation_id": operation_id, "task": task.to_dict()},
        )
        self._append(
            run_id,
            epoch,
            "operation_reserved",
            {
                "operation_id": operation_id,
                "task": task.to_dict(),
                "reservation": reservation.to_dict(),
            },
        )
        self._append(
            run_id,
            epoch,
            "operation_invoked",
            {"operation_id": operation_id, "task_id": task_id},
        )
        input_messages = tuple(state.messages_by_id[item] for item in input_message_ids)
        try:
            result = self._executor.execute(
                task,
                request=state.request,
                messages=input_messages,
                cancel=active.cancel,
                deadline=deadline,
            )
        except Exception as exc:
            current = self._load(run_id)
            if not current.status.terminal:
                self._append(
                    run_id,
                    epoch,
                    "operation_indeterminate",
                    {
                        "operation_id": operation_id,
                        "reason_code": "worker_exception",
                    },
                )
            raise ResearchWorkerFailure("worker operation failed indeterminately") from exc
        if not isinstance(result, WorkerResult):
            self._indeterminate_if_open(
                run_id, epoch, operation_id, "worker_contract_failed"
            )
            raise ResearchWorkerFailure("worker returned an invalid result type")
        current = self._load(run_id)
        if current.status.terminal or current.epoch != epoch:
            return
        try:
            stamped = self._stamp_result(current, task, result)
            usage = self._actual_usage(result.usage, stamped)
            if not usage.within(reservation):
                raise ResearchWorkerFailure("worker exceeded its durable reservation")
            candidate = current.ledger.clone()
            for message in stamped:
                self._validate_payload(message)
                candidate.apply_message(message)
            report_messages = [
                message
                for message in stamped
                if message.kind == MessageKind.REPORT_PROPOSED
            ]
            if report_messages:
                if role != WorkerRole.SYNTHESIZER or len(report_messages) != 1:
                    raise ResearchWorkerFailure(
                        "report proposal came from an invalid worker"
                    )
                draft = ReportDraft.from_mapping(report_messages[0].payload["report"])
                candidate.validate_report(
                    run_id=run_id,
                    prompt_suite=current.prompt_suite,
                    draft=draft,
                )
            self._append(
                run_id,
                epoch,
                "operation_settled",
                {
                    "operation_id": operation_id,
                    "usage": usage.to_dict(),
                    "messages": [message.to_dict() for message in stamped],
                },
            )
        except (ContractError, EvidenceAdmissionError, ResearchWorkerFailure):
            self._indeterminate_if_open(
                run_id, epoch, operation_id, "worker_contract_failed"
            )
            raise

    def _stamp_result(
        self, state: _RunState, task: ResearchTask, result: WorkerResult
    ) -> tuple[ResearchMessage, ...]:
        if result.consumed_message_ids != task.input_message_ids:
            raise ResearchWorkerFailure("worker did not consume the exact assigned inputs")
        if len(result.messages) > task.reservation.messages:
            raise ResearchWorkerFailure("worker emitted more messages than reserved")
        stamped: list[ResearchMessage] = []
        for index, draft in enumerate(result.messages, start=1):
            if not isinstance(draft, MessageDraft):
                raise ResearchWorkerFailure("worker emitted an invalid message draft")
            if draft.kind not in _ROLE_MESSAGE_KINDS[task.role]:
                raise ResearchWorkerFailure("worker emitted a message outside its role")
            if draft.input_message_ids != task.input_message_ids:
                raise ResearchWorkerFailure("worker message omitted assigned upstream inputs")
            message_id = f"message-{task.task_id}-{index:02d}"
            stamped.append(
                ResearchMessage(
                    schema_version=PROTOCOL_VERSION,
                    message_id=message_id,
                    run_id=task.run_id,
                    epoch=task.epoch,
                    task_id=task.task_id,
                    sender_worker_id=task.worker_id,
                    sender_role=task.role,
                    recipient_role=draft.recipient_role,
                    kind=draft.kind,
                    created_at=self._clock(),
                    input_message_ids=draft.input_message_ids,
                    payload=draft.payload,
                    payload_sha256=sha256_json(draft.payload),
                )
            )
        duplicate = set(state.messages_by_id).intersection(
            message.message_id for message in stamped
        )
        if duplicate:
            raise ResearchWorkerFailure("worker message identity collides with durable state")
        return tuple(stamped)

    @staticmethod
    def _validate_payload(message: ResearchMessage) -> None:
        payload = message.payload
        if message.kind == MessageKind.QUERY_PROPOSED:
            if set(payload) != {"query_id", "query", "purpose"}:
                raise ResearchWorkerFailure("query proposal has an invalid schema")
            if not all(isinstance(payload[name], str) and payload[name] for name in payload):
                raise ResearchWorkerFailure("query proposal contains invalid text")
            if len(payload["query"].encode("utf-8")) > 2_048:
                raise ResearchWorkerFailure("query proposal exceeds its bound")
        elif message.kind == MessageKind.FOLLOWUP_REQUESTED:
            if set(payload) != {"objective", "reason_code"}:
                raise ResearchWorkerFailure("follow-up request has an invalid schema")
            if not all(isinstance(value, str) and value for value in payload.values()):
                raise ResearchWorkerFailure("follow-up request contains invalid text")
        elif message.kind == MessageKind.REPORT_PROPOSED:
            if set(payload) != {"report"}:
                raise ResearchWorkerFailure("report proposal has an invalid schema")

    @staticmethod
    def _actual_usage(
        reported: BudgetVector, messages: tuple[ResearchMessage, ...]
    ) -> BudgetVector:
        documents = []
        evidence_count = 0
        for message in messages:
            if message.kind == MessageKind.DOCUMENT_READ:
                document = message.payload.get("document")
                if isinstance(document, Mapping):
                    documents.append(document)
                evidence = message.payload.get("evidence")
                if isinstance(evidence, list):
                    evidence_count += len(evidence)
        pdfs = [
            document
            for document in documents
            if document.get("media_type") == "application/pdf"
        ]
        pdf_pages = sum(
            len(document.get("pages", ()))
            for document in pdfs
            if isinstance(document.get("pages", ()), (list, tuple))
        )
        followups = sum(
            message.kind == MessageKind.FOLLOWUP_REQUESTED for message in messages
        )
        return BudgetVector(
            model_tokens=reported.model_tokens,
            search_attempts=reported.search_attempts,
            document_reads=len(documents),
            pdf_documents=len(pdfs),
            pdf_pages=pdf_pages,
            bytes=reported.bytes,
            messages=len(messages),
            evidence_records=evidence_count,
            followups=followups,
        )

    @staticmethod
    def _reservation_for(
        state: _RunState, stage: str, role: WorkerRole
    ) -> BudgetVector:
        budget = state.request.budget
        if role == WorkerRole.STRATEGIST:
            return BudgetVector(model_tokens=4_000, messages=8)
        if role == WorkerRole.SOURCE_SCOUT:
            return BudgetVector(
                search_attempts=min(3, budget.max_search_attempts),
                messages=16,
            )
        if role == WorkerRole.DOCUMENT_ANALYST:
            requested_reads = (
                max(1, len(state.request.urls) + len(state.request.attachments))
                if state.request.mode != ResearchMode.DEEP_RESEARCH
                else 3
            )
            document_reads = min(requested_reads, budget.max_document_reads)
            known_pdf = any(
                item.media_type == "application/pdf" for item in state.request.attachments
            ) or any(url.casefold().endswith(".pdf") for url in state.request.urls)
            if state.request.mode == ResearchMode.DEEP_RESEARCH:
                known_pdf = budget.max_pdf_documents > 0
            pdf_documents = min(1, budget.max_pdf_documents) if known_pdf else 0
            return BudgetVector(
                model_tokens=8_000
                if state.request.mode == ResearchMode.DEEP_RESEARCH
                else 0,
                document_reads=document_reads,
                pdf_documents=pdf_documents,
                pdf_pages=min(50, budget.max_pdf_pages) if pdf_documents else 0,
                bytes=min(max(document_reads, 1) * 8 * 1024 * 1024, budget.max_bytes),
                messages=32,
                evidence_records=64,
            )
        if role == WorkerRole.VERIFIER:
            return BudgetVector(
                model_tokens=6_000,
                messages=16,
                followups=1
                if stage == "verifier_initial" and budget.max_followups > 0
                else 0,
            )
        return BudgetVector(model_tokens=8_000, messages=4)

    def _preflight(self, request: ResearchRequest) -> str | None:
        cap = self._capabilities
        budget = request.budget
        if request.mode in {ResearchMode.QUICK_SEARCH, ResearchMode.DEEP_RESEARCH}:
            if not request.permissions.allow_web_search:
                return "web_search_not_permitted"
            if not cap.search_configured:
                return "search_not_configured"
            if not cap.search_operational:
                return "search_not_operational"
            if budget.max_search_queries == 0 or budget.max_search_attempts == 0:
                return "search_budget_unavailable"
        if request.mode in {ResearchMode.DOCUMENT_READ, ResearchMode.DEEP_RESEARCH}:
            if request.urls and not cap.remote_document_fetch:
                return "remote_document_fetch_unavailable"
            if request.mode == ResearchMode.DEEP_RESEARCH and not cap.remote_document_fetch:
                return "remote_document_fetch_unavailable"
        if request.attachments and not cap.local_document_parse:
            return "local_document_parse_unavailable"
        if request.mode == ResearchMode.LOCAL_ATTACHMENT and not cap.local_document_parse:
            return "local_document_parse_unavailable"
        if request.mode in {
            ResearchMode.DOCUMENT_READ,
            ResearchMode.LOCAL_ATTACHMENT,
            ResearchMode.DEEP_RESEARCH,
        } and (budget.max_document_reads == 0 or budget.max_bytes == 0):
            return "document_budget_unavailable"
        if request.mode == ResearchMode.DEEP_RESEARCH:
            if not request.permissions.allow_external_model:
                return "external_model_not_permitted"
            if not cap.external_model_configured:
                return "external_model_not_configured"
            if not all((cap.planner, cap.verifier, cap.synthesizer)):
                return "research_role_unavailable"
            if budget.max_model_tokens == 0:
                return "model_budget_unavailable"
            if (
                request.attachments
                and not request.permissions.allow_attachment_content_to_external_model
            ):
                return "attachment_model_use_not_permitted"
        return None

    def _publish_automatic_report(
        self,
        run_id: str,
        epoch: int,
        *,
        limitation_codes: tuple[str, ...] = (),
    ) -> None:
        for _ in range(8):
            state = self._load(run_id)
            if state.report is not None or state.status.terminal:
                return
            claims = []
            for claim in sorted(
                state.ledger.claims.values(), key=lambda item: item.claim_id
            ):
                if claim.status == ClaimStatus.SUPPORTED or (
                    claim.status == ClaimStatus.CONFLICTED
                    and any(
                        claim.claim_id in conflict.claim_ids
                        for conflict in state.ledger.conflicts.values()
                    )
                ):
                    citation_ids = state.ledger.citation_ids_for_claim(claim)
                    if citation_ids:
                        claims.append(
                            ReportClaim(
                                claim_id=claim.claim_id,
                                text=claim.statement,
                                citation_ids=citation_ids,
                            )
                        )
            limitations = set(limitation_codes)
            if not claims:
                limitations.add("no_supported_claims")
            if state.ledger.conflicts:
                limitations.add("conflicting_evidence")
            draft = ReportDraft(
                title="Research report",
                claims=tuple(claims),
                source_ids=tuple(sorted(state.ledger.sources)),
                conflict_ids=tuple(sorted(state.ledger.conflicts)),
                gap_ids=tuple(sorted(state.ledger.gaps)),
                limitation_codes=tuple(sorted(limitations)),
            )
            report = state.ledger.validate_report(
                run_id=run_id,
                prompt_suite=state.prompt_suite,
                draft=draft,
            )
            try:
                self._journal.append(
                    run_id,
                    "report_published",
                    {"report": report.to_dict()},
                    expected_epoch=epoch,
                    expected_sequence=state.sequence,
                )
                return
            except JournalCASMismatch:
                current = self._load(run_id)
                if current.report is not None or current.status.terminal:
                    return
                if current.epoch != epoch:
                    raise
        raise JournalCASMismatch("automatic report publication remained contended")

    def _finish(
        self,
        run_id: str,
        epoch: int,
        status: RunStatus,
        reason_code: str | None,
    ) -> None:
        if not status.terminal:
            raise ValueError("research finish status must be terminal")
        current = self._load(run_id)
        if current.status.terminal:
            return
        try:
            self._append(
                run_id,
                epoch,
                "run_terminal",
                {"status": status.value, "reason_code": reason_code},
            )
        except JournalCASMismatch:
            if not self._load(run_id).status.terminal:
                raise

    def _consume_dangling_operations(
        self,
        run_id: str,
        state: _RunState,
        *,
        reason_code: str,
        include_reserved: bool,
    ) -> None:
        for operation in tuple(state.operations.values()):
            if operation.state == "invoked" or (
                include_reserved and operation.state == "reserved"
            ):
                self._append(
                    run_id,
                    state.epoch,
                    "operation_indeterminate",
                    {
                        "operation_id": operation.operation_id,
                        "reason_code": reason_code,
                    },
                )
                state = self._load(run_id)
            elif operation.state == "reserved":
                self._append(
                    run_id,
                    state.epoch,
                    "operation_released",
                    {
                        "operation_id": operation.operation_id,
                        "reason_code": "not_invoked",
                    },
                )
                state = self._load(run_id)

    def _indeterminate_if_open(
        self, run_id: str, epoch: int, operation_id: str, reason_code: str
    ) -> None:
        current = self._load(run_id)
        operation = current.operations.get(operation_id)
        if (
            current.status.terminal
            or current.epoch != epoch
            or operation is None
            or operation.state not in {"reserved", "invoked"}
        ):
            return
        self._append(
            run_id,
            epoch,
            "operation_indeterminate",
            {"operation_id": operation_id, "reason_code": reason_code},
        )

    def _claim_execution(self, run_id: str, state: _RunState) -> str:
        if state.active_execution_id is not None:
            raise ResearchRunConflict("research run has an unrecovered execution lease")
        execution_id = (
            f"execution-e{state.epoch:02d}-"
            f"{sha256_text(f'{os.getpid()}:{time.time_ns()}')[:16]}"
        )
        self._journal.append(
            run_id,
            "execution_claimed",
            {"execution_id": execution_id},
            expected_epoch=state.epoch,
            expected_sequence=state.sequence,
        )
        return execution_id

    def _append(
        self, run_id: str, epoch: int, kind: str, data: Mapping[str, Any]
    ) -> ResearchEvent:
        for _ in range(8):
            latest = self._journal.replay(run_id)[-1]
            try:
                return self._journal.append(
                    run_id,
                    kind,
                    data,
                    expected_epoch=epoch,
                    expected_sequence=latest.sequence,
                )
            except JournalCASMismatch:
                current = self._journal.replay(run_id)[-1]
                if current.epoch != epoch or current.kind == "run_terminal":
                    raise
        raise JournalCASMismatch("research event cursor remained contended")

    def _stage_message_ids(self, run_id: str, stage: str | None) -> tuple[str, ...]:
        if stage is None:
            return ()
        state = self._load(run_id)
        task_ids = {
            operation.task.task_id
            for operation in state.operations.values()
            if operation.task.stage == stage and operation.state == "settled"
        }
        return tuple(
            message.message_id for message in state.messages if message.task_id in task_ids
        )

    def _load_authorized(self, run_id: str, principal_sha256: str) -> _RunState:
        state = self._load(run_id)
        self._authorize(state, principal_sha256)
        return state

    @staticmethod
    def _authorize(state: _RunState, principal_sha256: str) -> None:
        if state.principal_sha256 != principal_sha256:
            raise ResearchAuthorizationError("research run is not owned by this principal")

    @staticmethod
    def _principal_hash(principal_id: str) -> str:
        if (
            not isinstance(principal_id, str)
            or not principal_id
            or len(principal_id.encode("utf-8")) > 1_024
        ):
            raise ResearchAuthorizationError("research principal is invalid")
        return sha256_text(principal_id)

    @staticmethod
    def _run_id(request: ResearchRequest, principal_sha256: str) -> str:
        digest = sha256_json(
            {
                "principal_sha256": principal_sha256,
                "workspace_id": request.workspace_id,
                "idempotency_key": request.idempotency_key,
            }
        )
        return f"research-{digest[:24]}"

    def _load(self, run_id: str) -> _RunState:
        try:
            events = self._journal.replay(run_id)
            return self._fold(events)
        except (ResearchJournalError, ContractError, EvidenceAdmissionError) as exc:
            raise ResearchCoordinatorError("research run journal failed validation") from exc

    @staticmethod
    def _fold(events: tuple[ResearchEvent, ...]) -> _RunState:
        if not events or events[0].kind != "run_created":
            raise ResearchCoordinatorError("research run has no creation event")
        created = events[0]
        data = created.data
        if data.get("protocol_id") != PROTOCOL_ID:
            raise ResearchCoordinatorError("research run protocol is unsupported")
        request = ResearchRequest.from_mapping(data["request"])
        if sha256_json(request.to_dict()) != data.get("request_sha256"):
            raise ResearchCoordinatorError("research request hash does not match")
        if sha256_text(request.question) != data.get("question_sha256"):
            raise ResearchCoordinatorError("research question hash does not match")
        capabilities_raw = dict(data["capabilities"])
        capabilities_raw["provider_ids"] = tuple(capabilities_raw["provider_ids"])
        state = _RunState(
            request=request,
            principal_sha256=data["principal_sha256"],
            prompt_suite=_prompt_ref(data["prompt_suite"]),
            capabilities=ResearchCapabilities(**capabilities_raw),
            ledger=EvidenceLedger(
                attachment_ids=(item.attachment_id for item in request.attachments),
                allowed_urls=request.urls,
            ),
        )
        for event in events[1:]:
            state.sequence = event.sequence
            state.latest_event_id = event.event_id
            state.epoch = event.epoch
            if event.kind == "execution_claimed":
                if state.active_execution_id is not None:
                    raise ResearchCoordinatorError("research execution lease overlaps")
                state.active_execution_id = event.data["execution_id"]
            elif event.kind == "execution_released":
                if event.data["execution_id"] != state.active_execution_id:
                    raise ResearchCoordinatorError("research execution release is stale")
                state.active_execution_id = None
            elif event.kind == "status_changed":
                state.status = RunStatus(event.data["status"])
                state.reason_code = event.data.get("reason_code")
            elif event.kind == "task_assigned":
                task = _task(event.data["task"])
                if task.run_id != event.run_id or task.epoch != event.epoch:
                    raise ResearchCoordinatorError("research task identity is inconsistent")
                state.task_count += 1
                if task.role not in state.worker_roles:
                    state.worker_roles.append(task.role)
            elif event.kind == "operation_reserved":
                operation_id = event.data["operation_id"]
                if operation_id in state.operations:
                    raise ResearchCoordinatorError("research operation identity was reused")
                task = _task(event.data["task"])
                reservation = BudgetVector.from_mapping(event.data["reservation"])
                if reservation != task.reservation:
                    raise ResearchCoordinatorError("research operation reservation changed")
                state.operations[operation_id] = _Operation(
                    operation_id=operation_id,
                    task=task,
                    reservation=reservation,
                )
                state.reserved = state.reserved + reservation
            elif event.kind == "operation_invoked":
                operation = state.operations.get(event.data["operation_id"])
                if operation is None or operation.state != "reserved":
                    raise ResearchCoordinatorError("research invocation has no reservation")
                operation.state = "invoked"
            elif event.kind == "operation_settled":
                operation = state.operations.get(event.data["operation_id"])
                if operation is None or operation.state != "invoked":
                    raise ResearchCoordinatorError("research settlement has no invocation")
                usage = BudgetVector.from_mapping(event.data["usage"])
                if not usage.within(operation.reservation):
                    raise ResearchCoordinatorError("research settlement exceeds reservation")
                state.reserved = state.reserved - operation.reservation
                state.used = state.used + usage
                raw_messages = event.data["messages"]
                if not isinstance(raw_messages, list):
                    raise ResearchCoordinatorError("research settlement messages are invalid")
                for raw_message in raw_messages:
                    message = ResearchMessage.from_mapping(raw_message)
                    if message.message_id in state.messages_by_id:
                        raise ResearchCoordinatorError("research message identity was reused")
                    state.ledger.apply_message(message)
                    state.messages.append(message)
                    state.messages_by_id[message.message_id] = message
                operation.state = "settled"
                state.completed_stages.add(operation.task.stage)
            elif event.kind in {"operation_released", "operation_indeterminate"}:
                operation = state.operations.get(event.data["operation_id"])
                allowed = {"reserved"}
                if event.kind == "operation_indeterminate":
                    allowed.add("invoked")
                if operation is None or operation.state not in allowed:
                    raise ResearchCoordinatorError("research operation resolution is invalid")
                state.reserved = state.reserved - operation.reservation
                if event.kind == "operation_indeterminate":
                    state.used = state.used + operation.reservation
                    operation.state = "indeterminate"
                    state.completed_stages.add(operation.task.stage)
                else:
                    operation.state = "released"
            elif event.kind == "report_published":
                if state.report is not None:
                    raise ResearchCoordinatorError("research report was published twice")
                report = _report(event.data["report"])
                if report.run_id != event.run_id or report.prompt_suite != state.prompt_suite:
                    raise ResearchCoordinatorError("research report identity is inconsistent")
                state.report = report
            elif event.kind == "run_interrupted":
                state.status = RunStatus.INTERRUPTED
                state.reason_code = event.data["reason_code"]
                state.active_execution_id = None
            elif event.kind == "run_resumed":
                state.status = RunStatus.CREATED
                state.reason_code = None
                state.active_execution_id = None
            elif event.kind == "run_terminal":
                state.status = RunStatus(event.data["status"])
                if not state.status.terminal:
                    raise ResearchCoordinatorError("research terminal event is not terminal")
                state.reason_code = event.data.get("reason_code")
                state.active_execution_id = None
            else:
                raise ResearchCoordinatorError("research journal has an unknown event type")
        return state

    @staticmethod
    def _projection(run_id: str, state: _RunState) -> ResearchRunProjection:
        supported = sum(
            claim.status == ClaimStatus.SUPPORTED for claim in state.ledger.claims.values()
        )
        return ResearchRunProjection(
            protocol_id=PROTOCOL_ID,
            run_id=run_id,
            mode=state.request.mode,
            status=state.status,
            epoch=state.epoch,
            question_sha256=sha256_text(state.request.question),
            prompt_suite=state.prompt_suite,
            capabilities=state.capabilities,
            budget=state.request.budget,
            used=state.used,
            reserved=state.reserved,
            latest_sequence=state.sequence,
            latest_event_id=state.latest_event_id,
            worker_roles=_unique_roles(state.worker_roles),
            source_count=len(state.ledger.sources),
            document_count=len(state.ledger.documents),
            evidence_count=len(state.ledger.evidence),
            supported_claim_count=supported,
            conflict_count=len(state.ledger.conflicts),
            gap_count=len(state.ledger.gaps),
            report_sha256=state.report.markdown_sha256 if state.report else None,
            reason_code=state.reason_code,
        )

    @staticmethod
    def _public_event(event: ResearchEvent) -> PublicResearchEvent:
        data: dict[str, Any]
        event_type = event.kind
        if event.kind == "run_created":
            data = {
                "mode": event.data["request"]["mode"],
                "question_sha256": event.data["question_sha256"],
                "prompt_suite_sha256": event.data["prompt_suite"]["content_sha256"],
            }
        elif event.kind == "status_changed":
            data = {
                "status": event.data["status"],
                "reason_code": event.data.get("reason_code"),
            }
        elif event.kind == "task_assigned":
            task = event.data["task"]
            data = {
                "task_id": task["task_id"],
                "stage": task["stage"],
                "role": task["role"],
                "depth": task["depth"],
                "input_message_count": len(task["input_message_ids"]),
            }
        elif event.kind == "operation_reserved":
            data = {
                "operation_id": event.data["operation_id"],
                "task_id": event.data["task"]["task_id"],
                "reservation": event.data["reservation"],
            }
        elif event.kind == "operation_invoked":
            data = dict(event.data)
        elif event.kind == "operation_settled":
            messages = event.data["messages"]
            data = {
                "operation_id": event.data["operation_id"],
                "message_count": len(messages),
                "message_kinds": sorted({message["kind"] for message in messages}),
                "usage": event.data["usage"],
            }
            event_type = "task_completed"
        elif event.kind in {"operation_released", "operation_indeterminate"}:
            data = {
                "operation_id": event.data["operation_id"],
                "reason_code": event.data["reason_code"],
            }
        elif event.kind == "report_published":
            report = event.data["report"]
            data = {
                "report_sha256": report["markdown_sha256"],
                "claim_count": len(report["claim_ids"]),
                "citation_count": len(report["citation_ids"]),
                "source_count": len(report["source_ids"]),
            }
        elif event.kind == "run_terminal":
            data = {
                "status": event.data["status"],
                "reason_code": event.data.get("reason_code"),
            }
        elif event.kind == "run_resumed":
            data = {
                "from_epoch": event.data["from_epoch"],
                "prompt_suite_sha256": event.data["prompt_suite"]["content_sha256"],
            }
        elif event.kind in {"run_interrupted", "execution_claimed", "execution_released"}:
            data = {
                key: value
                for key, value in event.data.items()
                if key in {"execution_id", "reason_code"}
            }
        else:
            data = {}
        return PublicResearchEvent(
            protocol_id=PROTOCOL_ID,
            event_id=event.event_id,
            sequence=event.sequence,
            run_id=event.run_id,
            epoch=event.epoch,
            type=event_type,
            created_at=event.recorded_at,
            data=data,
        )


__all__ = [
    "DeepResearchCoordinator",
    "ResearchAuthorizationError",
    "ResearchBudgetExhausted",
    "ResearchCoordinatorError",
    "ResearchRunConflict",
    "ResearchStorageExhausted",
    "ResearchWorkerFailure",
]
