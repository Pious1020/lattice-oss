from __future__ import annotations

import asyncio
import base64
import hashlib
import threading
import time
from pathlib import Path

import pytest
from agent_orchestrator.deep_research import (
    BudgetVector,
    DeepResearchCoordinator,
    LocalAttachmentRef,
    MessageDraft,
    ResearchCapabilities,
    ResearchMode,
    ResearchPermissions,
    ResearchRequest,
    ResearchStorageExhausted,
    WorkerResult,
)
from agent_orchestrator.deep_research.contracts import (
    DOCUMENT_NORMALIZATION_VERSION,
    DocumentRecord,
    PageRecord,
    sha256_json,
    sha256_text,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.deep_research import (
    DeepResearchAPIError,
    DeepResearchTransport,
    ResearchRunRequest,
)
from api.deep_research_backend import (
    LazyProductionDeepResearchBackend,
    ProductionDeepResearchBackend,
)


class _Worker:
    def __init__(self, *, block: bool = False) -> None:
        self.block = block
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = 0

    def capabilities(self) -> ResearchCapabilities:
        return ResearchCapabilities(
            search_configured=True,
            search_operational=True,
            remote_document_fetch=True,
            local_document_parse=True,
            pdf_parse=True,
            cancellation="host_enforced",
            provider_ids=("fixture.search",),
        )

    def execute(self, task, *, request, messages, cancel, deadline) -> WorkerResult:
        del request, messages, deadline
        self.calls += 1
        self.entered.set()
        while self.block and not self.release.is_set() and not cancel.is_set():
            cancel.wait(0.005)
        return WorkerResult(
            consumed_message_ids=task.input_message_ids,
            messages=(),
            usage=BudgetVector(),
        )


class _Vault:
    def __init__(self) -> None:
        self.entries: dict[str, tuple[LocalAttachmentRef, bytes]] = {}
        self.released: list[str] = []

    def register(
        self, run_id: str, attachment: LocalAttachmentRef, content: bytes
    ) -> None:
        assert hashlib.sha256(content).hexdigest() == attachment.sha256
        assert len(content) == attachment.size_bytes
        self.entries[run_id] = (attachment, content)

    def release_run(self, run_id: str) -> None:
        self.entries.pop(run_id, None)
        self.released.append(run_id)


def _public_request(
    *,
    key: str = "research-once-0001",
    question: str = "What is the primary source?",
) -> ResearchRunRequest:
    return ResearchRunRequest(
        protocol_version="lattice.research/v1",
        idempotency_key=key,
        workspace_id="workspace-1",
        mode="quick_search",
        question=question,
        freshness="any",
        allow_web_search=True,
        allow_external_model=False,
        allow_attachment_content_to_external_model=False,
    )


def _attachment_request(*, key: str = "attachment-once-1") -> ResearchRunRequest:
    content = b"%PDF-1.4\n%%EOF\n"
    return ResearchRunRequest(
        protocol_version="lattice.research/v1",
        idempotency_key=key,
        workspace_id="workspace-1",
        mode="local_attachment",
        question="Read the attachment.",
        freshness="any",
        allow_web_search=False,
        allow_external_model=False,
        allow_attachment_content_to_external_model=False,
        attachment={
            "filename": "fixture.pdf",
            "declared_media_type": "application/pdf",
            "content_base64": base64.b64encode(content).decode("ascii"),
            "content_sha256": hashlib.sha256(content).hexdigest(),
        },
    )


def _backend(
    root: Path,
    worker: _Worker,
    *,
    vault: _Vault | None = None,
    max_active: int = 3,
    max_pending: int = 6,
    max_control: int = 2,
) -> ProductionDeepResearchBackend:
    coordinator = DeepResearchCoordinator(root, executor=worker)
    return ProductionDeepResearchBackend(
        coordinator,
        attachment_vault=vault,
        max_active=max_active,
        max_pending=max_pending,
        max_control=max_control,
        cancel_timeout_seconds=1,
    )


def _wait_terminal(
    backend: ProductionDeepResearchBackend,
    run_id: str,
    *,
    principal: str = "principal-1",
) -> dict:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        projection = backend.projection(run_id, principal_id=principal)
        if projection["status"] in {
            "completed",
            "partial",
            "canceled",
            "failed",
            "unavailable",
        }:
            return projection
        time.sleep(0.005)
    raise AssertionError("research run did not reach a terminal state")


def _shutdown(backend: ProductionDeepResearchBackend) -> None:
    asyncio.run(backend.shutdown(deadline_seconds=2))


def _wait_until(predicate, *, message: str) -> None:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError(message)


def test_backend_dispatches_durable_run_and_projects_replay(tmp_path: Path) -> None:
    worker = _Worker()
    backend = _backend(tmp_path / "research", worker)
    request = _public_request()
    try:
        started = backend.start(
            request.canonical_payload(),
            principal_id="principal-1",
            request_sha256=request.request_sha256(),
        )
        assert started["status"] == "created"
        projection = _wait_terminal(backend, started["run_id"])
        assert projection["status"] == "completed"
        assert projection["worker_roles"] == ["source_scout"]
        assert projection["report_sha256"] is not None

        events = backend.public_events(
            started["run_id"],
            principal_id="principal-1",
            after=0,
            limit=3,
        )
        assert len(events["events"]) == 3
        assert events["next_cursor"] == events["events"][-1]["sequence"]
        assert events["has_more"] is True

        report = backend.report(started["run_id"], principal_id="principal-1")
        assert report["report_sha256"] == projection["report_sha256"]
        assert "No structurally supported claim" in report["markdown"]
        assert backend.citations(
            started["run_id"], principal_id="principal-1"
        )["citations"] == []
        assert backend.documents(
            started["run_id"], principal_id="principal-1"
        )["documents"] == []
    finally:
        _shutdown(backend)


def test_backend_isolates_owners_and_idempotency_payloads(tmp_path: Path) -> None:
    backend = _backend(tmp_path / "research", _Worker())
    first = _public_request()
    try:
        started = backend.start(
            first.canonical_payload(),
            principal_id="principal-1",
            request_sha256=first.request_sha256(),
        )
        with pytest.raises(DeepResearchAPIError) as hidden:
            backend.projection(started["run_id"], principal_id="principal-2")
        assert hidden.value.code == "run_not_found"

        changed = _public_request(question="A different question")
        with pytest.raises(DeepResearchAPIError) as conflict:
            backend.start(
                changed.canonical_payload(),
                principal_id="principal-1",
                request_sha256=changed.request_sha256(),
            )
        assert conflict.value.code == "idempotency_conflict"
    finally:
        _shutdown(backend)


def test_backend_bounds_active_and_pending_dispatch(tmp_path: Path) -> None:
    worker = _Worker(block=True)
    root = tmp_path / "research"
    backend = _backend(
        root,
        worker,
        max_active=1,
        max_pending=1,
    )
    try:
        first = _public_request(key="research-capacity-1")
        second = _public_request(key="research-capacity-2")
        third = _public_request(key="research-capacity-3")
        backend.start(
            first.canonical_payload(),
            principal_id="principal-1",
            request_sha256=first.request_sha256(),
        )
        assert worker.entered.wait(1)
        backend.start(
            second.canonical_payload(),
            principal_id="principal-1",
            request_sha256=second.request_sha256(),
        )
        with pytest.raises(DeepResearchAPIError) as exhausted:
            backend.start(
                third.canonical_payload(),
                principal_id="principal-1",
                request_sha256=third.request_sha256(),
            )
        assert exhausted.value.code == "capacity_exhausted"
        assert len(tuple((root / "runs").glob("*.jsonl"))) == 2
        worker.release.set()
    finally:
        worker.release.set()
        _shutdown(backend)


def test_backend_cancel_propagates_to_active_worker(tmp_path: Path) -> None:
    worker = _Worker(block=True)
    backend = _backend(tmp_path / "research", worker, max_active=1, max_pending=1)
    request = _public_request()
    try:
        started = backend.start(
            request.canonical_payload(),
            principal_id="principal-1",
            request_sha256=request.request_sha256(),
        )
        assert worker.entered.wait(1)
        canceled = asyncio.run(
            backend.cancel(started["run_id"], principal_id="principal-1")
        )
        assert canceled["status"] == "canceled"
        assert _wait_terminal(backend, started["run_id"])["status"] == "canceled"
    finally:
        worker.release.set()
        _shutdown(backend)


def test_backend_attachment_bytes_are_ephemeral_and_run_scoped(tmp_path: Path) -> None:
    worker = _Worker(block=True)
    vault = _Vault()
    backend = _backend(tmp_path / "research", worker, vault=vault)
    content = b"%PDF-1.4\n%%EOF\n"
    digest = hashlib.sha256(content).hexdigest()
    request = ResearchRunRequest(
        protocol_version="lattice.research/v1",
        idempotency_key="attachment-once-1",
        workspace_id="workspace-1",
        mode="local_attachment",
        question="Read the attachment.",
        freshness="any",
        allow_web_search=False,
        allow_external_model=False,
        allow_attachment_content_to_external_model=False,
        attachment={
            "filename": "fixture.pdf",
            "declared_media_type": "application/pdf",
            "content_base64": base64.b64encode(content).decode("ascii"),
            "content_sha256": digest,
        },
    )
    try:
        started = backend.start(
            request.canonical_payload(),
            principal_id="principal-1",
            request_sha256=request.request_sha256(),
        )
        assert worker.entered.wait(1)
        assert vault.entries[started["run_id"]][1] == content
        projection = backend.projection(
            started["run_id"], principal_id="principal-1"
        )
        assert "attachment_bytes" not in str(projection)
        worker.release.set()
        _wait_terminal(backend, started["run_id"])
        _wait_until(
            lambda: started["run_id"] not in vault.entries,
            message="attachment custody was not released",
        )
        assert started["run_id"] not in vault.entries
        assert started["run_id"] in vault.released
    finally:
        worker.release.set()
        _shutdown(backend)


def test_backend_recovers_created_dispatch_gap_then_resumes(tmp_path: Path) -> None:
    worker = _Worker()
    coordinator = DeepResearchCoordinator(tmp_path / "research", executor=worker)
    request = ResearchRequest(
        mode=ResearchMode.QUICK_SEARCH,
        idempotency_key="resume-gap-0001",
        workspace_id="workspace-1",
        question="Recover this run.",
        permissions=ResearchPermissions(allow_web_search=True),
    )
    created = coordinator.start(request, "principal-1")
    backend = ProductionDeepResearchBackend(coordinator)
    try:
        backend.startup()
        interrupted = backend.projection(
            created.run_id, principal_id="principal-1"
        )
        assert interrupted["status"] == "interrupted"
        accepted = backend.resume(created.run_id, principal_id="principal-1")
        assert accepted["status"] == "created"
        assert accepted["resume_epoch"] == 1
        completed = _wait_terminal(backend, created.run_id)
        assert completed["status"] == "completed"
        assert completed["epoch"] == 1
    finally:
        _shutdown(backend)


def test_backend_cancels_recovered_unstarted_run_without_destroying_state(
    tmp_path: Path,
) -> None:
    worker = _Worker()
    coordinator = DeepResearchCoordinator(tmp_path / "research", executor=worker)
    request = ResearchRequest(
        mode=ResearchMode.QUICK_SEARCH,
        idempotency_key="cancel-recovered-gap",
        workspace_id="workspace-1",
        question="Cancel this recovered run.",
        permissions=ResearchPermissions(allow_web_search=True),
    )
    created = coordinator.start(request, "principal-1")
    backend = ProductionDeepResearchBackend(coordinator)
    try:
        backend.startup()
        assert backend.projection(
            created.run_id, principal_id="principal-1"
        )["status"] == "interrupted"

        canceled = asyncio.run(
            backend.cancel(created.run_id, principal_id="principal-1")
        )

        assert canceled["status"] == "canceled"
        assert canceled["reason_code"] == "canceled_before_dispatch"
        assert backend.projection(
            created.run_id, principal_id="principal-1"
        )["status"] == "canceled"
        assert worker.calls == 0
    finally:
        _shutdown(backend)


def test_transport_vertical_uses_strict_backend_projection(tmp_path: Path) -> None:
    backend = _backend(tmp_path / "research", _Worker())
    transport = DeepResearchTransport(
        backend=backend,
        principal_resolver=lambda _request: "principal-1",
    )
    app = FastAPI()
    app.include_router(transport.router)
    request = _public_request()
    try:
        with TestClient(app) as client:
            response = client.post(
                "/research/v1/runs",
                json=request.canonical_payload(),
            )
            assert response.status_code == 202
            run_id = response.json()["run_id"]
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                projection = client.get(f"/research/v1/runs/{run_id}")
                assert projection.status_code == 200, projection.json()
                if projection.json()["status"] == "completed":
                    break
                time.sleep(0.005)
            else:
                raise AssertionError("transport run did not complete")
            report = client.get(f"/research/v1/runs/{run_id}/report")
            assert report.status_code == 200
            assert hashlib.sha256(report.content).hexdigest() == (
                projection.json()["report_sha256"]
            )
            assert client.get(
                f"/research/v1/runs/{run_id}/citations"
            ).json()["citations"] == []
    finally:
        _shutdown(backend)


def test_queued_cancel_is_durable_and_never_executes_worker(tmp_path: Path) -> None:
    worker = _Worker(block=True)
    backend = _backend(
        tmp_path / "research",
        worker,
        max_active=1,
        max_pending=1,
    )
    first = _public_request(key="queued-cancel-first")
    second = _public_request(key="queued-cancel-second")
    try:
        backend.start(
            first.canonical_payload(),
            principal_id="principal-1",
            request_sha256=first.request_sha256(),
        )
        assert worker.entered.wait(1)
        queued = backend.start(
            second.canonical_payload(),
            principal_id="principal-1",
            request_sha256=second.request_sha256(),
        )
        canceled = asyncio.run(
            backend.cancel(queued["run_id"], principal_id="principal-1")
        )
        assert canceled["status"] == "canceled"
        assert canceled["reason_code"] == "canceled_before_dispatch"
        assert worker.calls == 1
    finally:
        worker.release.set()
        _shutdown(backend)


def test_concurrent_cancel_calls_share_one_control_mutation(tmp_path: Path) -> None:
    worker = _Worker(block=True)
    backend = _backend(tmp_path / "research", worker, max_control=1)
    request = _public_request(key="coalesced-cancel")
    started = backend.start(
        request.canonical_payload(),
        principal_id="principal-1",
        request_sha256=request.request_sha256(),
    )
    assert worker.entered.wait(1)
    entered = threading.Event()
    release = threading.Event()
    calls = 0
    original = backend._coordinator.cancel

    def blocked_cancel(*args, **kwargs):
        nonlocal calls
        calls += 1
        entered.set()
        assert release.wait(2)
        return original(*args, **kwargs)

    backend._coordinator.cancel = blocked_cancel

    async def scenario() -> tuple[dict, dict]:
        first = asyncio.create_task(
            backend.cancel(started["run_id"], principal_id="principal-1")
        )
        assert await asyncio.to_thread(entered.wait, 1)
        second = asyncio.create_task(
            backend.cancel(started["run_id"], principal_id="principal-1")
        )
        await asyncio.sleep(0)
        release.set()
        one, two = await asyncio.gather(first, second)
        return one, two

    try:
        first_result, second_result = asyncio.run(scenario())
        assert first_result == second_result
        assert first_result["status"] == "canceled"
        assert calls == 1
    finally:
        release.set()
        worker.release.set()
        _shutdown(backend)


class _PartialRegisterVault(_Vault):
    def register(
        self, run_id: str, attachment: LocalAttachmentRef, content: bytes
    ) -> None:
        super().register(run_id, attachment, content)
        raise RuntimeError("fixture register failure after mutation")


class _RaisingReleaseVault(_Vault):
    def release_run(self, run_id: str) -> None:
        self.released.append(run_id)
        raise RuntimeError("fixture release failure")


def test_partial_attachment_registration_is_released_and_creation_canceled(
    tmp_path: Path,
) -> None:
    vault = _PartialRegisterVault()
    backend = _backend(
        tmp_path / "research",
        _Worker(),
        vault=vault,
        max_active=1,
        max_pending=1,
    )
    request = _attachment_request(key="partial-register")
    try:
        with pytest.raises(DeepResearchAPIError) as failed:
            backend.start(
                request.canonical_payload(),
                principal_id="principal-1",
                request_sha256=request.request_sha256(),
            )
        assert failed.value.code == "research_operation_failed"
        assert vault.entries == {}
        assert len(vault.released) == 1
        run_id = next((tmp_path / "research" / "runs").glob("*.jsonl")).stem
        assert backend.projection(run_id, principal_id="principal-1")["status"] == (
            "canceled"
        )

        retry = _public_request(key="capacity-after-partial-register")
        accepted = backend.start(
            retry.canonical_payload(),
            principal_id="principal-1",
            request_sha256=retry.request_sha256(),
        )
        assert _wait_terminal(backend, accepted["run_id"])["status"] == "completed"
    finally:
        _shutdown(backend)


def test_raising_attachment_release_records_degradation_without_slot_leak(
    tmp_path: Path,
) -> None:
    vault = _RaisingReleaseVault()
    backend = _backend(
        tmp_path / "research",
        _Worker(),
        vault=vault,
        max_active=1,
        max_pending=1,
    )
    try:
        attachment = _attachment_request(key="raising-release")
        started = backend.start(
            attachment.canonical_payload(),
            principal_id="principal-1",
            request_sha256=attachment.request_sha256(),
        )
        assert _wait_terminal(backend, started["run_id"])["status"] == (
            "completed"
        )
        _wait_until(
            lambda: len(vault.released) == 1,
            message="raising vault release was not attempted",
        )
        for index in range(3):
            request = _public_request(key=f"capacity-after-release-{index}")
            accepted = backend.start(
                request.canonical_payload(),
                principal_id="principal-1",
                request_sha256=request.request_sha256(),
            )
            assert _wait_terminal(backend, accepted["run_id"])["status"] == (
                "completed"
            )
        capabilities = backend.capabilities()
        assert capabilities["modes"]["local_attachment"] is False
        assert any(
            "Attachment cleanup reported" in limitation
            for limitation in capabilities["limitations"]
        )
    finally:
        _shutdown(backend)


def test_unexpected_dispatch_future_is_recovered_as_interrupted(
    tmp_path: Path,
) -> None:
    backend = _backend(tmp_path / "research", _Worker())

    def escaped_execute(*_args, **_kwargs):
        raise RuntimeError("escaped executor failure")

    backend._coordinator.execute = escaped_execute
    request = _public_request(key="unexpected-future")
    try:
        started = backend.start(
            request.canonical_payload(),
            principal_id="principal-1",
            request_sha256=request.request_sha256(),
        )
        _wait_until(
            lambda: backend.projection(
                started["run_id"], principal_id="principal-1"
            )["status"]
            == "interrupted",
            message="escaped dispatch was not durably recovered",
        )
        assert any(
            "unexpected worker failure" in limitation
            for limitation in backend.capabilities()["limitations"]
        )
    finally:
        _shutdown(backend)


def test_disconnected_cancel_retains_control_slot_until_mutation_finishes(
    tmp_path: Path,
) -> None:
    worker = _Worker(block=True)
    backend = _backend(
        tmp_path / "research",
        worker,
        max_active=2,
        max_pending=1,
        max_control=1,
    )
    first = _public_request(key="disconnected-control-first")
    second = _public_request(key="disconnected-control-second")
    first_run = backend.start(
        first.canonical_payload(),
        principal_id="principal-1",
        request_sha256=first.request_sha256(),
    )["run_id"]
    second_run = backend.start(
        second.canonical_payload(),
        principal_id="principal-1",
        request_sha256=second.request_sha256(),
    )["run_id"]
    entered = threading.Event()
    release = threading.Event()
    original = backend._coordinator.cancel

    def blocked_cancel(run_id, *args, **kwargs):
        if run_id == first_run:
            entered.set()
            assert release.wait(2)
        return original(run_id, *args, **kwargs)

    backend._coordinator.cancel = blocked_cancel

    async def scenario() -> None:
        disconnected = asyncio.create_task(
            backend.cancel(first_run, principal_id="principal-1")
        )
        assert await asyncio.to_thread(entered.wait, 1)
        disconnected.cancel()
        with pytest.raises(asyncio.CancelledError):
            await disconnected
        with pytest.raises(DeepResearchAPIError) as exhausted:
            await backend.cancel(second_run, principal_id="principal-1")
        assert exhausted.value.code == "capacity_exhausted"
        release.set()

    try:
        asyncio.run(scenario())
        _wait_until(
            lambda: not backend._controls,
            message="disconnected control did not release its slot on completion",
        )
    finally:
        release.set()
        worker.release.set()
        _shutdown(backend)


def test_shutdown_fences_queued_work_with_a_saturated_control_pool(
    tmp_path: Path,
) -> None:
    worker = _Worker(block=True)
    backend = _backend(
        tmp_path / "research",
        worker,
        max_active=2,
        max_pending=2,
        max_control=1,
    )
    requests = [
        _public_request(key=f"blocked-shutdown-control-{index}")
        for index in range(4)
    ]
    run_ids = [
        backend.start(
            request.canonical_payload(),
            principal_id="principal-1",
            request_sha256=request.request_sha256(),
        )["run_id"]
        for request in requests
    ]
    _wait_until(lambda: worker.calls == 2, message="active workers did not start")
    entered = threading.Event()
    release = threading.Event()
    original = backend._coordinator.cancel

    def blocked_cancel(run_id, *args, **kwargs):
        if run_id == run_ids[0]:
            entered.set()
            assert release.wait(2)
        return original(run_id, *args, **kwargs)

    backend._coordinator.cancel = blocked_cancel

    async def scenario() -> float:
        control = asyncio.create_task(
            backend.cancel(run_ids[0], principal_id="principal-1")
        )
        assert await asyncio.to_thread(entered.wait, 1)
        started_at = time.monotonic()
        with pytest.raises(RuntimeError, match="did not quiesce"):
            await backend.shutdown(deadline_seconds=0.05)
        elapsed = time.monotonic() - started_at
        assert worker.calls == 2
        for queued_run_id in run_ids[2:]:
            queued = backend.projection(
                queued_run_id,
                principal_id="principal-1",
            )
            assert queued["status"] == "canceled"
            assert queued["reason_code"] == "canceled_before_dispatch"
        after_close = _public_request(key="blocked-shutdown-after-close")
        with pytest.raises(DeepResearchAPIError) as closed:
            backend.start(
                after_close.canonical_payload(),
                principal_id="principal-1",
                request_sha256=after_close.request_sha256(),
            )
        assert closed.value.code == "research_unavailable"
        release.set()
        await asyncio.wait_for(control, timeout=2)
        await asyncio.sleep(0.05)
        assert worker.calls == 2
        return elapsed

    try:
        assert asyncio.run(scenario()) < 0.5
    finally:
        release.set()
        worker.release.set()


def test_duplicate_resume_replays_the_strict_accepted_envelope(tmp_path: Path) -> None:
    worker = _Worker(block=True)
    coordinator = DeepResearchCoordinator(tmp_path / "research", executor=worker)
    request = ResearchRequest(
        mode=ResearchMode.QUICK_SEARCH,
        idempotency_key="duplicate-resume",
        workspace_id="workspace-1",
        question="Recover this run once.",
        permissions=ResearchPermissions(allow_web_search=True),
    )
    created = coordinator.start(request, "principal-1")
    backend = ProductionDeepResearchBackend(coordinator)
    try:
        backend.startup()
        first = backend.resume(created.run_id, principal_id="principal-1")
        second = backend.resume(created.run_id, principal_id="principal-1")
        assert first == second
        assert second == {
            "protocol_version": "lattice.research/v1",
            "run_id": created.run_id,
            "status": "created",
            "epoch": 0,
            "resume_epoch": 1,
        }
    finally:
        worker.release.set()
        _shutdown(backend)


class _KnownURLWorker(_Worker):
    def capabilities(self) -> ResearchCapabilities:
        return ResearchCapabilities(
            remote_document_fetch=True,
            pdf_parse=True,
            cancellation="host_enforced",
            provider_ids=("fixture.document",),
        )

    def execute(self, task, *, request, messages, cancel, deadline) -> WorkerResult:
        del messages, cancel, deadline
        text = "Known URL evidence."
        page = PageRecord(1, text, sha256_text(text), "embedded")
        document_sha256 = sha256_text("known URL PDF bytes")
        extraction_sha256 = sha256_json(
            {
                "normalization_version": DOCUMENT_NORMALIZATION_VERSION,
                "pages": [
                    {
                        "page_number": 1,
                        "text_sha256": page.text_sha256,
                        "text_source": "embedded",
                    }
                ],
            }
        )
        document = DocumentRecord(
            document_id="document-known-url",
            artifact_id=f"artifact-{document_sha256[:24]}",
            source_id=None,
            attachment_id=None,
            requested_url=request.urls[0],
            final_url=request.urls[0],
            discovery_result_id=None,
            document_sha256=document_sha256,
            extraction_sha256=extraction_sha256,
            normalization_version=DOCUMENT_NORMALIZATION_VERSION,
            media_type="application/pdf",
            parser_id="fixture-parser",
            parser_version="1",
            parser_policy_version="lattice.document-parse/v1",
            pages=(page,),
            chunks=(),
            retrieved_at="2026-07-18T12:00:00Z",
        )
        return WorkerResult(
            task.input_message_ids,
            (
                MessageDraft(
                    "document_read",
                    {"document": document.to_dict(), "evidence": []},
                    input_message_ids=task.input_message_ids,
                ),
            ),
            BudgetVector(bytes=128),
        )


def test_known_url_document_without_search_source_survives_strict_transport(
    tmp_path: Path,
) -> None:
    backend = _backend(tmp_path / "research", _KnownURLWorker())
    transport = DeepResearchTransport(
        backend=backend,
        principal_resolver=lambda _request: "principal-1",
    )
    app = FastAPI()
    app.include_router(transport.router)
    request = ResearchRunRequest(
        protocol_version="lattice.research/v1",
        idempotency_key="known-url-document",
        workspace_id="workspace-1",
        mode="document_read",
        question="Read this PDF.",
        known_url="https://example.org/known.pdf",
        freshness="any",
        allow_web_search=True,
        allow_external_model=False,
        allow_attachment_content_to_external_model=False,
    )
    try:
        with TestClient(app) as client:
            started = client.post(
                "/research/v1/runs", json=request.canonical_payload()
            )
            assert started.status_code == 202
            run_id = started.json()["run_id"]
            _wait_terminal(backend, run_id)
            documents = client.get(f"/research/v1/runs/{run_id}/documents")
            assert documents.status_code == 200
            [document] = documents.json()["documents"]
            assert document["canonical_url"] == "https://example.org/known.pdf"
            assert "source_id" not in document
            assert "attachment_id" not in document
    finally:
        _shutdown(backend)


def test_document_and_lifecycle_capabilities_are_composed_truthfully(
    tmp_path: Path,
) -> None:
    class LocalOnlyWorker(_Worker):
        def capabilities(self) -> ResearchCapabilities:
            return ResearchCapabilities(
                local_document_parse=True,
                pdf_parse=True,
                cancellation="host_enforced",
            )

    backend = _backend(tmp_path / "research", LocalOnlyWorker())
    before = backend.capabilities()
    assert before["modes"]["document_read"] is False
    assert before["modes"]["local_attachment"] is True
    _shutdown(backend)
    after = backend.capabilities()
    assert after["configured"] is False
    assert after["operational"] is False
    assert not any(after["modes"].values())
    assert not any(
        value
        for value in after["features"].values()
        if isinstance(value, bool)
    )
    assert not any(
        value
        for value in after["worker"].values()
        if isinstance(value, bool)
    )


def test_storage_exhaustion_maps_to_fixed_capacity_error(tmp_path: Path) -> None:
    backend = _backend(tmp_path / "research", _Worker())

    def exhausted(*_args, **_kwargs):
        raise ResearchStorageExhausted("private storage detail")

    backend._coordinator.start = exhausted
    request = _public_request(key="storage-exhausted")
    try:
        with pytest.raises(DeepResearchAPIError) as error:
            backend.start(
                request.canonical_payload(),
                principal_id="principal-1",
                request_sha256=request.request_sha256(),
            )
        assert (error.value.code, error.value.status_code, error.value.message) == (
            "capacity_exhausted",
            503,
            "",
        )
    finally:
        _shutdown(backend)


def test_lazy_backend_is_inert_keyless_and_rebuilds_across_lifespans(
    tmp_path: Path,
) -> None:
    root = tmp_path / "lazy-research"
    calls: list[tuple[Path, str | None]] = []

    def builder(path: Path, *, api_key: str | None):
        calls.append((path, api_key))
        return _backend(path, _Worker())

    lazy = LazyProductionDeepResearchBackend(root, api_key=None, builder=builder)
    assert calls == []
    assert not root.exists()
    asyncio.run(lazy.shutdown(deadline_seconds=1))
    assert calls == []
    assert not root.exists()

    async def lifespan() -> None:
        await lazy.startup()
        capabilities = await lazy.capabilities()
        assert capabilities["configured"] is True
        await lazy.shutdown(deadline_seconds=1)

    asyncio.run(lifespan())
    asyncio.run(lifespan())
    assert calls == [(root, None), (root, None)]


def test_lazy_backend_construction_does_not_block_event_loop(tmp_path: Path) -> None:
    entered = threading.Event()
    release = threading.Event()

    def builder(path: Path, *, api_key: str | None):
        assert api_key is None
        entered.set()
        assert release.wait(2)
        return _backend(path, _Worker())

    lazy = LazyProductionDeepResearchBackend(
        tmp_path / "lazy-research",
        builder=builder,
    )

    async def scenario() -> None:
        discovery = asyncio.create_task(lazy.capabilities())
        assert await asyncio.to_thread(entered.wait, 1)
        await asyncio.sleep(0)
        assert not discovery.done()
        release.set()
        assert (await discovery)["configured"] is True
        await lazy.shutdown(deadline_seconds=1)

    try:
        asyncio.run(scenario())
    finally:
        release.set()
