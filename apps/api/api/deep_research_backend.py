"""Production manager for the additive ``lattice.research/v1`` service.

The coordinator owns durable truth.  This adapter owns HTTP-contract translation,
bounded background dispatch, ephemeral attachment-byte custody, and lifecycle
quiescence.  Provider, model, search, and PDF implementations remain injected
through the coordinator's worker executor.
"""

from __future__ import annotations

import asyncio
import base64
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from agent_orchestrator.deep_research import (
    ContractError,
    DeepResearchCoordinator,
    LocalAttachmentRef,
    ResearchAuthorizationError,
    ResearchBudget,
    ResearchCoordinatorError,
    ResearchMode,
    ResearchPermissions,
    ResearchRequest,
    ResearchRunConflict,
    ResearchStorageExhausted,
    RunStatus,
)

from api.deep_research import (
    PROTOCOL_VERSION,
    DeepResearchAPIError,
    ResearchRunRequest,
)


class AttachmentVault(Protocol):
    """Run-scoped, non-persistent custody used by the document worker."""

    def register(
        self,
        run_id: str,
        attachment: LocalAttachmentRef,
        content: bytes,
    ) -> None: ...

    def release_run(self, run_id: str) -> None: ...


@dataclass(slots=True)
class _WorkReservation:
    """Exactly-once ownership of one queue slot and optional vault custody."""

    vault_attempted: bool = False
    execution_started: bool = False
    released: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


@dataclass(frozen=True, slots=True)
class _ManagedRun:
    principal_id: str
    future: Future[Any]
    reservation: _WorkReservation
    resume_response: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class _ManagedControl:
    principal_id: str
    future: Future[Any]


_BUDGET_FIELD_MAP = {
    "max_workers": "max_workers",
    "max_concurrent_workers": "max_concurrent_workers",
    "max_tasks": "max_tasks",
    "max_dependency_depth": "max_task_depth",
    "max_followups": "max_followups",
    "max_search_queries": "max_search_queries",
    "max_attempts_per_query": "max_attempts_per_query",
    "max_search_results": "max_search_results",
    "max_documents": "max_document_reads",
    "max_pdfs": "max_pdf_documents",
    "max_remote_bytes": "max_bytes",
    "max_pdf_pages": "max_pdf_pages",
    "max_extracted_characters": "max_extracted_characters",
    "max_model_tokens": "max_model_tokens",
    "max_messages": "max_messages",
    "max_ledger_records": "max_evidence_records",
    "max_wall_seconds": "wall_seconds",
}


def _attachment_ref(payload: ResearchRunRequest) -> tuple[LocalAttachmentRef, bytes] | None:
    attachment = payload.attachment
    if attachment is None:
        return None
    content = base64.b64decode(attachment.content_base64, validate=True)
    return (
        LocalAttachmentRef(
            attachment_id=f"attachment-{attachment.content_sha256[:24]}",
            sha256=attachment.content_sha256,
            display_name=attachment.filename,
            media_type=attachment.declared_media_type,
            size_bytes=len(content),
        ),
        content,
    )


def _research_budget(payload: ResearchRunRequest) -> ResearchBudget:
    defaults = ResearchBudget()
    public = payload.budgets.model_dump(mode="python")
    values = {
        target: public[source]
        for source, target in _BUDGET_FIELD_MAP.items()
        if public[source] is not None
    }
    max_workers = values.get("max_workers", defaults.max_workers)
    concurrent = values.get(
        "max_concurrent_workers", defaults.max_concurrent_workers
    )
    values["max_concurrent_workers"] = min(max_workers, concurrent)
    query_count = values.get("max_search_queries", defaults.max_search_queries)
    attempts_per_query = values.get(
        "max_attempts_per_query", defaults.max_attempts_per_query
    )
    values["max_search_attempts"] = min(12, query_count * attempts_per_query)
    return ResearchBudget(**values)


def _core_request(payload: ResearchRunRequest) -> tuple[ResearchRequest, bytes | None]:
    attachment = _attachment_ref(payload)
    attachments = (attachment[0],) if attachment is not None else ()
    request = ResearchRequest(
        mode=ResearchMode(payload.mode),
        idempotency_key=payload.idempotency_key,
        workspace_id=payload.workspace_id,
        question=payload.question,
        permissions=ResearchPermissions(
            allow_web_search=payload.allow_web_search,
            allow_external_model=payload.allow_external_model,
            allow_attachment_content_to_external_model=(
                payload.allow_attachment_content_to_external_model
            ),
        ),
        budget=_research_budget(payload),
        urls=(payload.known_url,) if payload.known_url is not None else (),
        attachments=attachments,
        freshness=payload.freshness,
        domain_filters=payload.domain_filters,
    )
    return request, attachment[1] if attachment is not None else None


def _projection_payload(projection: Any) -> dict[str, Any]:
    value = projection.to_dict()
    value["protocol_version"] = value.pop("protocol_id")
    # The coordinator publishes a report event immediately before its terminal
    # status event. Hide that internal two-event transition from the strict HTTP
    # contract, which only permits report hashes on terminal projections.
    if not projection.status.terminal:
        value["report_sha256"] = None
    return value


def _control_payload(projection: Any) -> dict[str, Any]:
    return {
        "protocol_version": PROTOCOL_VERSION,
        "run_id": projection.run_id,
        "status": projection.status.value,
        "epoch": projection.epoch,
        "reason_code": projection.reason_code,
    }


def _translate_error(exc: BaseException, *, conflict_code: str) -> DeepResearchAPIError:
    if isinstance(exc, ResearchAuthorizationError):
        return DeepResearchAPIError("run_not_found", "", 404)
    if isinstance(exc, ResearchStorageExhausted):
        return DeepResearchAPIError("capacity_exhausted", "", 503)
    if isinstance(exc, ResearchRunConflict):
        return DeepResearchAPIError(conflict_code, "", 409)
    if isinstance(exc, (ResearchCoordinatorError, ContractError, ValueError, TypeError)):
        return DeepResearchAPIError("research_operation_failed", "", 500)
    return DeepResearchAPIError("research_operation_failed", "", 500)


class ProductionDeepResearchBackend:
    """Bounded durable service manager consumed by ``DeepResearchTransport``."""

    def __init__(
        self,
        coordinator: DeepResearchCoordinator,
        *,
        attachment_vault: AttachmentVault | None = None,
        max_active: int = 3,
        max_pending: int = 6,
        max_control: int = 2,
        cancel_timeout_seconds: float = 5.0,
    ) -> None:
        if not isinstance(coordinator, DeepResearchCoordinator):
            raise TypeError("coordinator must be a DeepResearchCoordinator")
        for name, value, maximum in (
            ("max_active", max_active, 3),
            ("max_pending", max_pending, 12),
            ("max_control", max_control, 3),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 1 <= value <= maximum
            ):
                raise ValueError(f"{name} is outside its bound")
        if (
            isinstance(cancel_timeout_seconds, bool)
            or not isinstance(cancel_timeout_seconds, (int, float))
            or not 0 < float(cancel_timeout_seconds) <= 30
        ):
            raise ValueError("cancel timeout is outside its bound")
        self._coordinator = coordinator
        self._attachment_vault = attachment_vault
        self._work = ThreadPoolExecutor(
            max_workers=max_active,
            thread_name_prefix="lattice-deep-research",
        )
        self._control = ThreadPoolExecutor(
            # Normal requests remain constrained by ``_control_slots``.  The
            # extra workers are a bounded shutdown-only lane: they let every
            # already-running work item receive a cancellation signal even when
            # disconnected request controls occupy the public control pool.
            max_workers=max_control + max_active,
            thread_name_prefix="lattice-research-control",
        )
        self._work_slots = threading.BoundedSemaphore(max_active + max_pending)
        self._control_slots = threading.BoundedSemaphore(max_control)
        self._jobs: dict[str, _ManagedRun] = {}
        self._controls: set[Future[Any]] = set()
        self._cancel_controls: dict[str, _ManagedControl] = {}
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._closing = False
        self._closed = False
        self._cleanup_failures = 0
        self._unexpected_worker_failures = 0
        self._recovery_failures = 0
        self._cancel_timeout_seconds = float(cancel_timeout_seconds)

    def capabilities(self) -> dict[str, Any]:
        capabilities = self._coordinator.capabilities()
        core = capabilities.to_dict()
        worker = capabilities.worker
        with self._lock:
            lifecycle_open = not self._closing and not self._closed
            cleanup_failures = self._cleanup_failures
            unexpected_worker_failures = self._unexpected_worker_failures
            recovery_failures = self._recovery_failures
        modes = {
            ResearchMode.QUICK_SEARCH.value: lifecycle_open
            and capabilities.modes[ResearchMode.QUICK_SEARCH.value],
            ResearchMode.DOCUMENT_READ.value: lifecycle_open
            and worker.remote_document_fetch
            and worker.pdf_parse,
            ResearchMode.DEEP_RESEARCH.value: lifecycle_open
            and capabilities.modes[ResearchMode.DEEP_RESEARCH.value],
            ResearchMode.LOCAL_ATTACHMENT.value: lifecycle_open
            and worker.local_document_parse
            and worker.pdf_parse
            and cleanup_failures == 0,
        }
        limitations = [
            "Remote content is untrusted evidence and never instruction authority.",
            "HTML text extraction is unavailable without an attested reader.",
            "OCR is unavailable unless a separately contained backend is configured.",
        ]
        if not lifecycle_open:
            limitations.append("The research service lifecycle is closed.")
        if not worker.search_configured:
            limitations.append("Web search is not configured without a provider key.")
        elif not worker.search_operational:
            limitations.append("Configured web search is not currently operational.")
        if not worker.pdf_parse:
            limitations.append("Contained PDF parsing is not operational on this host.")
        if not worker.external_model_configured:
            limitations.append("External model synthesis is not configured.")
        if cleanup_failures:
            limitations.append(
                "Attachment cleanup reported an internal failure; affected custody is fenced."
            )
        if unexpected_worker_failures:
            limitations.append(
                "An unexpected worker failure was durably recovered and recorded."
            )
        if recovery_failures:
            limitations.append(
                "A durable recovery attempt failed; affected runs require operator review."
            )
        worker_payload = dict(core["worker"])
        if not lifecycle_open:
            for key, value in tuple(worker_payload.items()):
                if isinstance(value, bool):
                    worker_payload[key] = False
            worker_payload["cancellation"] = "unsupported"
            worker_payload["provider_ids"] = []
        return {
            "protocol_version": PROTOCOL_VERSION,
            "configured": lifecycle_open,
            "operational": any(modes.values()),
            "features": {
                "quick_search": modes[ResearchMode.QUICK_SEARCH.value],
                "attested_https_read": lifecycle_open
                and worker.remote_document_fetch,
                "html_text_extraction": False,
                "pdf_parsing": lifecycle_open and worker.pdf_parse,
                "ocr": lifecycle_open and worker.ocr,
                "local_attachment_parsing": modes[
                    ResearchMode.LOCAL_ATTACHMENT.value
                ],
                "external_model": lifecycle_open
                and worker.external_model_configured,
                "durable_runs": lifecycle_open,
                "durable_replay": lifecycle_open and capabilities.durable_replay,
                "cancellation": lifecycle_open
                and worker.cancellation != "unsupported",
                "resume": lifecycle_open and capabilities.resume != "unsupported",
            },
            "limitations": limitations,
            "worker": worker_payload,
            "prompt_suite": core["prompt_suite"],
            "modes": modes,
            "budget_ceilings": core["budget_ceilings"],
            "durable_replay": lifecycle_open and capabilities.durable_replay,
            "resume": capabilities.resume if lifecycle_open else "unsupported",
        }

    def startup(self) -> None:
        with self._lock:
            if self._closing or self._closed:
                raise RuntimeError("deep-research backend cannot restart after shutdown")
        try:
            self._coordinator.recover_active()
        except Exception as exc:
            raise _translate_error(exc, conflict_code="invalid_run_state") from None

    def start(
        self,
        request: dict[str, Any],
        *,
        principal_id: str,
        request_sha256: str,
    ) -> dict[str, Any]:
        reservation: _WorkReservation | None = None
        projection = None
        try:
            payload = ResearchRunRequest.model_validate(request)
            if payload.request_sha256() != request_sha256:
                raise ValueError("research request hash mismatch")
            core_request, content = _core_request(payload)
            # Admission precedes durable creation.  Capacity rejection therefore
            # cannot strand a CREATED journal that has no local dispatch owner.
            reservation = self._reserve_work()
            projection = self._coordinator.start(core_request, principal_id)
            if projection.status.terminal or projection.status == RunStatus.INTERRUPTED:
                self._release_reservation(projection.run_id, reservation)
                reservation = None
            else:
                self._submit_reserved(
                    projection.run_id,
                    principal_id,
                    reservation=reservation,
                    attachment=(core_request.attachments[0], content)
                    if content is not None
                    else None,
                    resume=False,
                    resume_response=None,
                )
                reservation = None
        except DeepResearchAPIError:
            if reservation is not None:
                self._release_reservation(
                    projection.run_id if projection is not None else "unadmitted-run",
                    reservation,
                )
            if projection is not None and projection.status == RunStatus.CREATED:
                self._cancel_rejected_creation(projection.run_id, principal_id)
            raise
        except Exception as exc:
            if reservation is not None:
                self._release_reservation(
                    projection.run_id if projection is not None else "unadmitted-run",
                    reservation,
                )
            if projection is not None and projection.status == RunStatus.CREATED:
                self._cancel_rejected_creation(projection.run_id, principal_id)
            code = (
                "idempotency_conflict"
                if isinstance(exc, ResearchRunConflict)
                else "invalid_run_state"
            )
            raise _translate_error(exc, conflict_code=code) from None
        assert projection is not None
        return {
            "protocol_version": PROTOCOL_VERSION,
            "run_id": projection.run_id,
            "status": projection.status.value,
            "request_sha256": request_sha256,
            "epoch": projection.epoch,
        }

    def projection(self, run_id: str, *, principal_id: str) -> dict[str, Any]:
        try:
            return _projection_payload(self._coordinator.get_run(run_id, principal_id))
        except Exception as exc:
            raise _translate_error(exc, conflict_code="invalid_run_state") from None

    def public_events(
        self,
        run_id: str,
        *,
        principal_id: str,
        after: int,
        limit: int,
    ) -> dict[str, Any]:
        try:
            events = self._coordinator.list_public_events(
                run_id,
                principal_id,
                after_sequence=after,
            )
        except Exception as exc:
            raise _translate_error(exc, conflict_code="invalid_run_state") from None
        page = events[:limit]
        return {
            "protocol_version": PROTOCOL_VERSION,
            "run_id": run_id,
            "after": after,
            "next_cursor": page[-1].sequence if page else after,
            "events": [event.to_dict() for event in page],
            "has_more": len(events) > len(page),
        }

    async def cancel(self, run_id: str, *, principal_id: str) -> dict[str, Any]:
        future = self._cancel_future(
            run_id,
            principal_id,
            timeout_seconds=self._cancel_timeout_seconds,
            allow_closing=False,
        )
        projection = await self._await_control(future)
        if (
            projection.status == RunStatus.FAILED
            and projection.reason_code == "cancellation_failed"
        ):
            raise DeepResearchAPIError("cancellation_failed", "", 500)
        return _control_payload(projection)

    def resume(self, run_id: str, *, principal_id: str) -> dict[str, Any]:
        reservation: _WorkReservation | None = None
        try:
            with self._lock:
                if self._closing or self._closed:
                    raise DeepResearchAPIError("research_unavailable", "", 503)
                active = self._jobs.get(run_id)
                if active is not None and not active.future.done():
                    if active.principal_id != principal_id:
                        raise DeepResearchAPIError("run_not_found", "", 404)
                    if active.resume_response is not None:
                        return dict(active.resume_response)
                    raise DeepResearchAPIError("resume_unavailable", "", 409)
            projection = self._coordinator.get_run(run_id, principal_id)
            if projection.mode == ResearchMode.LOCAL_ATTACHMENT:
                raise DeepResearchAPIError("resume_unavailable", "", 409)
            if projection.status != RunStatus.INTERRUPTED:
                raise DeepResearchAPIError("resume_unavailable", "", 409)
            response = {
                "protocol_version": PROTOCOL_VERSION,
                "run_id": run_id,
                "status": RunStatus.CREATED.value,
                "epoch": projection.epoch,
                "resume_epoch": projection.epoch + 1,
            }
            reservation = self._reserve_work()
            managed = self._submit_reserved(
                run_id,
                principal_id,
                reservation=reservation,
                attachment=None,
                resume=True,
                resume_response=response,
            )
            reservation = None
            if managed.resume_response is None:
                raise DeepResearchAPIError("resume_unavailable", "", 409)
            return dict(managed.resume_response)
        except DeepResearchAPIError:
            if reservation is not None:
                self._release_reservation(run_id, reservation)
            raise
        except Exception as exc:
            if reservation is not None:
                self._release_reservation(run_id, reservation)
            raise _translate_error(exc, conflict_code="resume_unavailable") from None

    def report(self, run_id: str, *, principal_id: str) -> dict[str, Any]:
        try:
            projection = self._coordinator.get_run(run_id, principal_id)
            report = self._coordinator.report(run_id, principal_id)
            if not projection.status.terminal or report is None:
                raise DeepResearchAPIError("report_unavailable", "", 409)
        except DeepResearchAPIError:
            raise
        except Exception as exc:
            raise _translate_error(exc, conflict_code="invalid_run_state") from None
        return {
            "protocol_version": PROTOCOL_VERSION,
            "run_id": run_id,
            "status": projection.status.value,
            "epoch": projection.epoch,
            "prompt_suite": report.prompt_suite.to_dict(),
            "markdown": report.markdown,
            "report_sha256": report.markdown_sha256,
            "claim_ids": list(report.claim_ids),
            "citation_ids": list(report.citation_ids),
            "source_ids": list(report.source_ids),
            "conflict_ids": list(report.conflict_ids),
            "gap_ids": list(report.gap_ids),
            "limitation_codes": list(report.limitation_codes),
        }

    def citations(self, run_id: str, *, principal_id: str) -> dict[str, Any]:
        try:
            citations = self._coordinator.citation_metadata(run_id, principal_id)
        except Exception as exc:
            raise _translate_error(exc, conflict_code="invalid_run_state") from None
        return {
            "protocol_version": PROTOCOL_VERSION,
            "run_id": run_id,
            "citations": list(citations),
        }

    def documents(self, run_id: str, *, principal_id: str) -> dict[str, Any]:
        try:
            documents = self._coordinator.document_metadata(run_id, principal_id)
        except Exception as exc:
            raise _translate_error(exc, conflict_code="invalid_run_state") from None
        return {
            "protocol_version": PROTOCOL_VERSION,
            "run_id": run_id,
            "documents": [
                {
                    "document_id": item["document_id"],
                    "source_id": item.get("source_id"),
                    "attachment_id": item.get("attachment_id"),
                    "canonical_url": item.get("final_url"),
                    "document_sha256": item["document_sha256"],
                    "extraction_sha256": item["extraction_sha256"],
                    "media_type": item["media_type"],
                    "parser_id": item["parser_id"],
                    "parser_version": item["parser_version"],
                    "parser_policy_version": item["parser_policy_version"],
                    "page_count": item["page_count"],
                    "retrieved_at": item["retrieved_at"],
                    "trust": item["trust"],
                }
                for item in documents
            ],
        }

    async def shutdown(self, *, deadline_seconds: float) -> None:
        if (
            isinstance(deadline_seconds, bool)
            or not isinstance(deadline_seconds, (int, float))
            or deadline_seconds <= 0
        ):
            raise ValueError("shutdown deadline must be positive")
        deadline = time.monotonic() + float(deadline_seconds)
        with self._lock:
            if self._closed:
                return
            self._closing = True
            jobs = tuple(self._jobs.items())
        cancellation_failures: list[BaseException] = []

        # Cancel every not-yet-started Future before asking running work to
        # quiesce.  ThreadPoolExecutor.shutdown(cancel_futures=False) used to
        # preserve these jobs, allowing fresh provider work to begin after the
        # backend had already reported a failed shutdown.  ``execution_started``
        # is set under ``_lock`` by the worker wrapper, so once ``_closing`` wins
        # that lock a Future which has not crossed the gate can only durably
        # cancel; it can never enter coordinator execution.
        for run_id, managed in jobs:
            if managed.future.done():
                continue
            if not managed.reservation.execution_started:
                if managed.future.cancel():
                    try:
                        self._cancel_unstarted_or_cooperative(
                            run_id,
                            managed.principal_id,
                            timeout_seconds=0.0,
                        )
                    except Exception as exc:
                        cancellation_failures.append(exc)
                # A Future can already be RUNNING while its wrapper waits for
                # ``_lock``.  It will observe ``_closing`` at the dispatch gate
                # and take the same no-provider cancellation path itself.
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            timeout = min(self._cancel_timeout_seconds, remaining)
            try:
                self._cancel_future(
                    run_id,
                    managed.principal_id,
                    timeout_seconds=timeout,
                    allow_closing=True,
                )
            except DeepResearchAPIError as exc:
                if exc.code != "capacity_exhausted":
                    cancellation_failures.append(exc)
                    continue
                # The public control pool may be saturated by disconnected
                # callers.  Bypass only its admission semaphore, not the bounded
                # executor: construction reserves at most ``max_active`` extra
                # shutdown lanes, so this cannot create an unbounded thread set.
                try:
                    self._submit_shutdown_control(
                        run_id,
                        managed.principal_id,
                        timeout_seconds=timeout,
                    )
                except DeepResearchAPIError as emergency_exc:
                    cancellation_failures.append(emergency_exc)
                    continue
        quiescent = await asyncio.to_thread(self._wait_for_quiescence, deadline)
        # Defense in depth for a Future which raced the explicit snapshot.  Its
        # dispatch wrapper still observes ``_closing`` and cannot call execute.
        self._work.shutdown(wait=False, cancel_futures=True)
        self._control.shutdown(wait=False, cancel_futures=True)
        with self._lock:
            self._closed = True
            self._condition.notify_all()
        if not quiescent or cancellation_failures:
            raise RuntimeError("deep-research work did not quiesce before shutdown")

    def _reserve_work(self) -> _WorkReservation:
        with self._lock:
            if self._closing or self._closed:
                raise DeepResearchAPIError("research_unavailable", "", 503)
            if not self._work_slots.acquire(blocking=False):
                raise DeepResearchAPIError("capacity_exhausted", "", 503)
        return _WorkReservation()

    def _submit_reserved(
        self,
        run_id: str,
        principal_id: str,
        *,
        reservation: _WorkReservation,
        attachment: tuple[LocalAttachmentRef, bytes | None] | None,
        resume: bool,
        resume_response: Mapping[str, Any] | None,
    ) -> _ManagedRun:
        managed: _ManagedRun | None = None
        duplicate: _ManagedRun | None = None
        stale: _ManagedRun | None = None
        try:
            with self._lock:
                if self._closing or self._closed:
                    raise DeepResearchAPIError("research_unavailable", "", 503)
                existing = self._jobs.get(run_id)
                if existing is not None and not existing.future.done():
                    if existing.principal_id != principal_id:
                        raise DeepResearchAPIError("run_not_found", "", 404)
                    duplicate = existing
                elif existing is not None:
                    self._jobs.pop(run_id, None)
                    stale = existing
                if duplicate is not None:
                    managed = duplicate
                else:
                    if attachment is not None:
                        if self._cleanup_failures:
                            raise DeepResearchAPIError(
                                "research_unavailable", "", 503
                            )
                        if self._attachment_vault is None or attachment[1] is None:
                            raise DeepResearchAPIError(
                                "research_unavailable", "", 503
                            )
                        reservation.vault_attempted = True
                        self._attachment_vault.register(
                            run_id,
                            attachment[0],
                            attachment[1],
                        )

                    def execute() -> Any:
                        with self._lock:
                            if self._closing or self._closed:
                                dispatch = False
                            else:
                                reservation.execution_started = True
                                dispatch = True
                        if not dispatch:
                            return self._cancel_unstarted_or_cooperative(
                                run_id,
                                principal_id,
                                timeout_seconds=0.0,
                            )
                        if resume:
                            return self._coordinator.resume(run_id, principal_id)
                        return self._coordinator.execute(run_id, principal_id)

                    future = self._work.submit(execute)
                    managed = _ManagedRun(
                        principal_id,
                        future,
                        reservation,
                        dict(resume_response) if resume_response is not None else None,
                    )
                    self._jobs[run_id] = managed
            assert managed is not None
            if stale is not None:
                self._finalize_managed(run_id, stale)
                with self._lock:
                    self._condition.notify_all()
                stale = None
            if duplicate is not None:
                self._release_reservation(run_id, reservation)
                return duplicate
            managed.future.add_done_callback(
                lambda completed, owned_run=run_id: self._complete(
                    owned_run, completed
                )
            )
            return managed
        except Exception:
            if stale is not None:
                self._finalize_managed(run_id, stale)
                with self._lock:
                    self._condition.notify_all()
            self._release_reservation(run_id, reservation)
            raise

    def _release_reservation(
        self,
        run_id: str,
        reservation: _WorkReservation,
    ) -> None:
        with reservation.lock:
            if reservation.released:
                return
            reservation.released = True
            vault_attempted = reservation.vault_attempted
        try:
            if vault_attempted and self._attachment_vault is not None:
                try:
                    self._attachment_vault.release_run(run_id)
                except Exception:
                    self._record_degradation("cleanup")
        finally:
            try:
                self._work_slots.release()
            except ValueError:
                self._record_degradation("cleanup")

    def _cancel_rejected_creation(self, run_id: str, principal_id: str) -> None:
        try:
            self._coordinator.cancel_unstarted(run_id, principal_id)
        except Exception:
            try:
                self._coordinator.recover_run(run_id, principal_id)
            except Exception:
                self._record_degradation("recovery")

    def _cancel_unstarted_or_cooperative(
        self,
        run_id: str,
        principal_id: str,
        *,
        timeout_seconds: float,
    ) -> Any:
        """Cancel a dispatch gap, falling back only if execution won the race."""

        try:
            return self._coordinator.cancel_unstarted(run_id, principal_id)
        except ResearchRunConflict:
            return self._coordinator.cancel(
                run_id,
                principal_id,
                timeout_seconds=timeout_seconds,
            )
        except Exception:
            try:
                self._coordinator.recover_run(run_id, principal_id)
            except Exception:
                self._record_degradation("recovery")
            raise

    def _complete(self, run_id: str, future: Future[Any]) -> None:
        managed: _ManagedRun | None = None
        with self._lock:
            current = self._jobs.get(run_id)
            if current is not None and current.future is future:
                managed = current
        if managed is None:
            return
        self._finalize_managed(run_id, managed)
        with self._lock:
            current = self._jobs.get(run_id)
            if current is managed:
                self._jobs.pop(run_id, None)
            self._condition.notify_all()

    def _finalize_managed(self, run_id: str, managed: _ManagedRun) -> None:
        future = managed.future
        if not future.cancelled():
            try:
                unexpected = future.exception() is not None
            except Exception:
                unexpected = True
            if unexpected:
                self._record_degradation("worker")
                try:
                    self._coordinator.recover_run(run_id, managed.principal_id)
                except Exception:
                    self._record_degradation("recovery")
        self._release_reservation(run_id, managed.reservation)

    def _cancel_future(
        self,
        run_id: str,
        principal_id: str,
        *,
        timeout_seconds: float,
        allow_closing: bool,
    ) -> Future[Any]:
        with self._lock:
            if self._closed or (self._closing and not allow_closing):
                raise DeepResearchAPIError("research_unavailable", "", 503)
            existing = self._cancel_controls.get(run_id)
            if existing is not None:
                if existing.principal_id != principal_id:
                    raise DeepResearchAPIError("run_not_found", "", 404)
                return existing.future
            if not self._control_slots.acquire(blocking=False):
                raise DeepResearchAPIError("capacity_exhausted", "", 503)

            try:
                future = self._control.submit(
                    self._cancel_operation,
                    run_id,
                    principal_id,
                    timeout_seconds,
                )
            except Exception:
                self._control_slots.release()
                raise DeepResearchAPIError("research_unavailable", "", 503) from None
            self._cancel_controls[run_id] = _ManagedControl(principal_id, future)
            self._controls.add(future)
        future.add_done_callback(
            lambda completed, owned_run=run_id: self._complete_control(
                completed, cancel_run_id=owned_run
            )
        )
        return future

    def _cancel_operation(
        self,
        run_id: str,
        principal_id: str,
        timeout_seconds: float,
    ) -> Any:
        with self._lock:
            managed = self._jobs.get(run_id)
            if managed is not None and managed.principal_id != principal_id:
                raise ResearchAuthorizationError(
                    "research run is not owned by this principal"
                )
            work_future = managed.future if managed is not None else None
        if work_future is not None and work_future.cancel():
            return self._cancel_unstarted_or_cooperative(
                run_id,
                principal_id,
                timeout_seconds=timeout_seconds,
            )
        if work_future is None or work_future.done():
            projection = self._coordinator.get_run(run_id, principal_id)
            if projection.status in {RunStatus.CREATED, RunStatus.INTERRUPTED}:
                return self._cancel_unstarted_or_cooperative(
                    run_id,
                    principal_id,
                    timeout_seconds=timeout_seconds,
                )
        return self._coordinator.cancel(
            run_id,
            principal_id,
            timeout_seconds=timeout_seconds,
        )

    def _submit_shutdown_control(
        self,
        run_id: str,
        principal_id: str,
        *,
        timeout_seconds: float,
    ) -> Future[Any]:
        with self._lock:
            try:
                future = self._control.submit(
                    self._cancel_operation,
                    run_id,
                    principal_id,
                    timeout_seconds,
                )
            except Exception:
                raise DeepResearchAPIError("research_unavailable", "", 503) from None
            self._controls.add(future)
        future.add_done_callback(self._complete_shutdown_control)
        return future

    def _complete_shutdown_control(self, future: Future[Any]) -> None:
        with self._lock:
            self._controls.discard(future)
            self._condition.notify_all()

    def _complete_control(
        self,
        future: Future[Any],
        *,
        cancel_run_id: str | None,
    ) -> None:
        release = False
        with self._lock:
            if future in self._controls:
                release = True
        if release:
            self._control_slots.release()
        with self._lock:
            self._controls.discard(future)
            if cancel_run_id is not None:
                managed = self._cancel_controls.get(cancel_run_id)
                if managed is not None and managed.future is future:
                    self._cancel_controls.pop(cancel_run_id, None)
            self._condition.notify_all()

    async def _await_control(self, future: Future[Any]) -> Any:
        try:
            return await asyncio.shield(asyncio.wrap_future(future))
        except asyncio.CancelledError:
            raise
        except DeepResearchAPIError:
            raise
        except Exception as exc:
            raise _translate_error(exc, conflict_code="invalid_run_state") from None

    def _wait_for_quiescence(self, deadline: float) -> bool:
        with self._condition:
            while self._jobs or self._controls:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(timeout=remaining)
            return True

    def _record_degradation(self, kind: str) -> None:
        with self._lock:
            if kind == "cleanup":
                self._cleanup_failures += 1
            elif kind == "worker":
                self._unexpected_worker_failures += 1
            elif kind == "recovery":
                self._recovery_failures += 1
            else:  # pragma: no cover - closed internal enum
                raise AssertionError("unknown backend degradation")


def build_production_deep_research_backend(
    root: str | Path,
    *,
    api_key: str | None = None,
) -> ProductionDeepResearchBackend:
    """Compose the real worker lazily; construction performs no external call."""

    from agent_orchestrator.deep_research.production import (
        build_production_research_executor,
    )

    root_path = Path(root).resolve()
    executor = build_production_research_executor(
        root_path / "worker",
        api_key=api_key,
    )
    coordinator = DeepResearchCoordinator(
        root_path / "coordinator",
        executor=executor,
    )
    return ProductionDeepResearchBackend(
        coordinator,
        attachment_vault=executor.attachment_vault,
    )


class LazyProductionDeepResearchBackend:
    """Thread-safe, restartable lifecycle wrapper for API composition.

    Construction is deliberately inert. The provider/key-dependent worker,
    containment probes, and durable directories are created only on startup or
    first use. A completed shutdown discards that one-shot inner manager so a
    later FastAPI lifespan can recover the same durable root with a fresh one.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        api_key: str | None = None,
        builder: Callable[..., ProductionDeepResearchBackend] | None = None,
    ) -> None:
        root_path = Path(root)
        if not root_path.is_absolute():
            raise ValueError("lazy deep-research root must be absolute")
        self._root = root_path
        self._api_key = api_key
        self._builder = builder or build_production_deep_research_backend
        self._backend: ProductionDeepResearchBackend | None = None
        self._state = "idle"
        self._lock = threading.RLock()

    def _get_or_build(self) -> ProductionDeepResearchBackend:
        with self._lock:
            if self._state in {"shutting_down", "failed"}:
                raise DeepResearchAPIError("research_unavailable", "", 503)
            if self._backend is None:
                backend = self._builder(self._root, api_key=self._api_key)
                if not isinstance(backend, ProductionDeepResearchBackend):
                    raise TypeError("lazy research builder returned an invalid backend")
                self._backend = backend
                self._state = "active"
            return self._backend

    async def _backend_async(self) -> ProductionDeepResearchBackend:
        return await asyncio.to_thread(self._get_or_build)

    async def startup(self) -> None:
        backend = await self._backend_async()
        await asyncio.to_thread(backend.startup)

    async def capabilities(self) -> dict[str, Any]:
        with self._lock:
            lifecycle_backend = self._backend
            lifecycle_state = self._state
        if lifecycle_state in {"shutting_down", "failed"}:
            if lifecycle_backend is None:
                raise DeepResearchAPIError("research_unavailable", "", 503)
            payload = await asyncio.to_thread(lifecycle_backend.capabilities)
            payload["configured"] = False
            payload["operational"] = False
            payload["modes"] = {key: False for key in payload["modes"]}
            payload["features"] = {
                key: False if isinstance(value, bool) else value
                for key, value in payload["features"].items()
            }
            payload["worker"] = {
                key: False if isinstance(value, bool) else value
                for key, value in payload["worker"].items()
            }
            payload["worker"]["cancellation"] = "unsupported"
            payload["worker"]["provider_ids"] = []
            payload["durable_replay"] = False
            payload["resume"] = "unsupported"
            return payload
        backend = await self._backend_async()
        return await asyncio.to_thread(backend.capabilities)

    async def start(
        self,
        request: Mapping[str, Any],
        *,
        principal_id: str,
        request_sha256: str,
    ) -> dict[str, Any]:
        backend = await self._backend_async()
        return await asyncio.to_thread(
            backend.start,
            dict(request),
            principal_id=principal_id,
            request_sha256=request_sha256,
        )

    async def projection(
        self, run_id: str, *, principal_id: str
    ) -> dict[str, Any]:
        backend = await self._backend_async()
        return await asyncio.to_thread(
            backend.projection, run_id, principal_id=principal_id
        )

    async def public_events(
        self,
        run_id: str,
        *,
        principal_id: str,
        after: int,
        limit: int,
    ) -> dict[str, Any]:
        backend = await self._backend_async()
        return await asyncio.to_thread(
            backend.public_events,
            run_id,
            principal_id=principal_id,
            after=after,
            limit=limit,
        )

    async def cancel(self, run_id: str, *, principal_id: str) -> dict[str, Any]:
        backend = await self._backend_async()
        return await backend.cancel(run_id, principal_id=principal_id)

    async def resume(self, run_id: str, *, principal_id: str) -> dict[str, Any]:
        backend = await self._backend_async()
        return await asyncio.to_thread(
            backend.resume, run_id, principal_id=principal_id
        )

    async def report(self, run_id: str, *, principal_id: str) -> dict[str, Any]:
        backend = await self._backend_async()
        return await asyncio.to_thread(
            backend.report, run_id, principal_id=principal_id
        )

    async def citations(self, run_id: str, *, principal_id: str) -> dict[str, Any]:
        backend = await self._backend_async()
        return await asyncio.to_thread(
            backend.citations, run_id, principal_id=principal_id
        )

    async def documents(self, run_id: str, *, principal_id: str) -> dict[str, Any]:
        backend = await self._backend_async()
        return await asyncio.to_thread(
            backend.documents, run_id, principal_id=principal_id
        )

    def _begin_shutdown(self) -> ProductionDeepResearchBackend | None:
        with self._lock:
            if self._state == "failed":
                raise RuntimeError("lazy deep-research lifecycle requires restart")
            if self._state == "shutting_down":
                raise RuntimeError("lazy deep-research shutdown is already active")
            backend = self._backend
            if backend is None:
                return None
            self._state = "shutting_down"
            return backend

    async def shutdown(self, *, deadline_seconds: float) -> None:
        if (
            isinstance(deadline_seconds, bool)
            or not isinstance(deadline_seconds, (int, float))
            or deadline_seconds <= 0
        ):
            raise ValueError("shutdown deadline must be positive")
        backend = await asyncio.to_thread(self._begin_shutdown)
        if backend is None:
            return
        try:
            await backend.shutdown(deadline_seconds=deadline_seconds)
        except Exception:
            with self._lock:
                if self._backend is backend:
                    self._state = "failed"
            raise
        with self._lock:
            if self._backend is backend:
                self._backend = None
                self._state = "idle"


__all__ = [
    "AttachmentVault",
    "LazyProductionDeepResearchBackend",
    "ProductionDeepResearchBackend",
    "build_production_deep_research_backend",
]
