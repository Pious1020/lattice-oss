from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from agent_orchestrator.deep_research import (
    BudgetVector,
    DeepResearchCoordinator,
    MessageDraft,
    ReportClaim,
    ReportDraft,
    ResearchAuthorizationError,
    ResearchBudget,
    ResearchCapabilities,
    ResearchPermissions,
    ResearchRequest,
    ResearchRunConflict,
    ResearchTask,
    RunStatus,
    WorkerResult,
    WorkerRole,
)
from agent_orchestrator.deep_research.contracts import (
    DOCUMENT_CHUNK_POLICY_VERSION,
    DOCUMENT_NORMALIZATION_VERSION,
    ClaimRecord,
    ChunkRecord,
    DocumentRecord,
    EvidenceRecord,
    GapRecord,
    PageRecord,
    SourceRecord,
    canonical_json,
    sha256_json,
    sha256_text,
)
from agent_orchestrator.deep_research.testing import ScriptedWorkerExecutor


FULL_CAPABILITIES = ResearchCapabilities(
    search_configured=True,
    search_operational=True,
    remote_document_fetch=True,
    local_document_parse=True,
    pdf_parse=True,
    external_model_configured=True,
    planner=True,
    verifier=True,
    synthesizer=True,
    provider_ids=("deterministic",),
)


class _ManualMonotonic:
    def __init__(self, value: float) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def _quick_request(
    *,
    key: str = "request-1",
    question: str = "What is bounded?",
    budget: ResearchBudget | None = None,
) -> ResearchRequest:
    return ResearchRequest(
        mode="quick_search",
        idempotency_key=key,
        workspace_id="workspace-1",
        question=question,
        permissions=ResearchPermissions(allow_web_search=True),
        budget=budget or ResearchBudget(),
    )


def _query_result(task: ResearchTask) -> WorkerResult:
    return WorkerResult(
        consumed_message_ids=task.input_message_ids,
        messages=(
            MessageDraft(
                kind="query_proposed",
                payload={
                    "query_id": "query-1",
                    "query": "bounded research",
                    "purpose": "answer",
                },
                input_message_ids=task.input_message_ids,
            ),
        ),
        usage=BudgetVector(search_attempts=1),
    )


def _deep_scripts() -> dict[str, Any]:
    shared: dict[str, Any] = {}

    def strategy(*, task: ResearchTask, **_: Any) -> WorkerResult:
        return WorkerResult(
            task.input_message_ids,
            (
                MessageDraft(
                    "query_proposed",
                    {
                        "query_id": "query-1",
                        "query": "bounded orchestration",
                        "purpose": "answer",
                    },
                    input_message_ids=task.input_message_ids,
                ),
            ),
            BudgetVector(model_tokens=100),
        )

    def scout(*, task: ResearchTask, **_: Any) -> WorkerResult:
        source = SourceRecord(
            source_id="search-result-1",
            search_result_id="search-result-1",
            candidate_url="https://example.com/research",
            title="Example research",
            provider_id="deterministic",
            metadata_sha256=sha256_text("metadata"),
            snippet_sha256=sha256_text("snippet"),
            dedupe_key="https://example.com/research",
            query_ids=("query-1",),
            attempt_ids=("attempt-1",),
            query_message_ids=task.input_message_ids,
            retrieval_time="2026-01-01T00:00:00Z",
        )
        return WorkerResult(
            task.input_message_ids,
            (
                MessageDraft(
                    "source_found",
                    {"source": source.to_dict()},
                    input_message_ids=task.input_message_ids,
                ),
            ),
            BudgetVector(search_attempts=1),
        )

    def analyst(*, task: ResearchTask, **_: Any) -> WorkerResult:
        text = "The research lane is bounded."
        raw_sha = sha256_text("raw document bytes")
        page = PageRecord(1, text, sha256_text(text), "embedded")
        chunk_identity = {
            "document_sha256": raw_sha,
            "page": 1,
            "char_start": 0,
            "char_end": len(text),
            "text_sha256": sha256_text(text),
            "policy_version": DOCUMENT_CHUNK_POLICY_VERSION,
        }
        chunk_sha = sha256_json(chunk_identity)
        chunk = ChunkRecord(
            chunk_id=f"chunk-{chunk_sha[:24]}",
            chunk_sha256=chunk_sha,
            document_sha256=raw_sha,
            page=1,
            char_start=0,
            char_end=len(text),
            text=text,
            text_sha256=sha256_text(text),
            policy_version=DOCUMENT_CHUNK_POLICY_VERSION,
        )
        extraction_sha = sha256_json(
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
            document_id="document-1",
            artifact_id=f"artifact-{raw_sha[:24]}",
            source_id="search-result-1",
            attachment_id=None,
            requested_url="https://example.com/research",
            final_url="https://example.com/research",
            discovery_result_id="search-result-1",
            document_sha256=raw_sha,
            extraction_sha256=extraction_sha,
            normalization_version=DOCUMENT_NORMALIZATION_VERSION,
            media_type="text/html",
            parser_id="deterministic-parser",
            parser_version="1",
            parser_policy_version="lattice.document-parse/v1",
            pages=(page,),
            chunks=(chunk,),
        )
        citation_sha = sha256_json(
            {
                "document_sha256": raw_sha,
                "extraction_sha256": extraction_sha,
                "page": 1,
                "page_text_sha256": page.text_sha256,
                "chunk_sha256": chunk_sha,
                "excerpt_start": 0,
                "excerpt_end": len(text),
                "excerpt_sha256": sha256_text(text),
            }
        )
        evidence = EvidenceRecord(
            evidence_id="evidence-1",
            citation_id=f"cite-{citation_sha[:24]}",
            document_id=document.document_id,
            document_sha256=raw_sha,
            extraction_sha256=extraction_sha,
            page_number=1,
            page_text_sha256=page.text_sha256,
            chunk_id=chunk.chunk_id,
            chunk_sha256=chunk_sha,
            start_offset=0,
            end_offset=len(text),
            excerpt=text,
            excerpt_sha256=sha256_text(text),
        )
        shared["evidence"] = evidence
        claim = ClaimRecord("claim-1", text, (evidence.evidence_id,))
        return WorkerResult(
            task.input_message_ids,
            (
                MessageDraft(
                    "document_read",
                    {"document": document.to_dict(), "evidence": [evidence.to_dict()]},
                    input_message_ids=task.input_message_ids,
                ),
                MessageDraft(
                    "claim_proposed",
                    {"claim": claim.to_dict()},
                    input_message_ids=task.input_message_ids,
                ),
            ),
            BudgetVector(model_tokens=100, bytes=1_024),
        )

    def verifier(*, task: ResearchTask, **_: Any) -> WorkerResult:
        return WorkerResult(
            task.input_message_ids,
            (
                MessageDraft(
                    "claim_reviewed",
                    {
                        "claim_id": "claim-1",
                        "verdict": "supported",
                        "reason_codes": ["exact_binding"],
                    },
                    input_message_ids=task.input_message_ids,
                ),
            ),
            BudgetVector(model_tokens=100),
        )

    def synthesis(*, task: ResearchTask, **_: Any) -> WorkerResult:
        evidence = shared["evidence"]
        draft = ReportDraft(
            title="Ignored free-form title",
            claims=(
                ReportClaim(
                    claim_id="claim-1",
                    text="The research lane is bounded.",
                    citation_ids=(evidence.citation_id,),
                ),
            ),
            source_ids=("search-result-1",),
        )
        return WorkerResult(
            task.input_message_ids,
            (
                MessageDraft(
                    "report_proposed",
                    {"report": draft.to_dict()},
                    input_message_ids=task.input_message_ids,
                ),
            ),
            BudgetVector(model_tokens=100),
        )

    return {
        "strategy": strategy,
        "scout_initial": scout,
        "analyst_initial": analyst,
        "verifier_initial": verifier,
        "synthesis": synthesis,
    }


def test_mode_plans_and_exact_upstream_ids_with_deterministic_replay(
    tmp_path: Path,
) -> None:
    executor = ScriptedWorkerExecutor(
        _deep_scripts(), capabilities=FULL_CAPABILITIES
    )
    coordinator = DeepResearchCoordinator(tmp_path.resolve(), executor=executor)
    request = ResearchRequest(
        mode="deep_research",
        idempotency_key="deep-1",
        workspace_id="workspace-1",
        question="Is the research lane bounded?",
        permissions=ResearchPermissions(
            allow_web_search=True,
            allow_external_model=True,
        ),
    )
    created = coordinator.start(request, "principal-1")
    outcome = coordinator.execute(created.run_id, "principal-1")
    assert outcome.status == RunStatus.COMPLETED
    assert [call.task.role for call in executor.calls] == [
        WorkerRole.STRATEGIST,
        WorkerRole.SOURCE_SCOUT,
        WorkerRole.DOCUMENT_ANALYST,
        WorkerRole.VERIFIER,
        WorkerRole.SYNTHESIZER,
    ]
    for call in executor.calls:
        assert call.message_ids == call.task.input_message_ids
    assert executor.calls[1].message_ids
    assert executor.calls[2].message_ids
    report = coordinator.report(created.run_id, "principal-1")
    assert report is not None
    assert report.markdown.startswith("# Research report\n")
    assert report.citations[0].citation_id in report.markdown
    assert report.citations[0].document_sha256 == sha256_text("raw document bytes")
    citations = coordinator.citation_metadata(created.run_id, "principal-1")
    assert citations == (report.citations[0].to_dict(),)
    with pytest.raises(ResearchAuthorizationError):
        coordinator.citation_metadata(created.run_id, "other-principal")
    assert coordinator.get_run(created.run_id, "principal-1") == outcome
    assert coordinator.report(created.run_id, "principal-1") == report


def test_deep_plan_allows_only_one_coordinator_controlled_followup(
    tmp_path: Path,
) -> None:
    monotonic = _ManualMonotonic(100.0)
    scripts = _deep_scripts()
    initial_verifier = scripts["verifier_initial"]

    def verifier_with_followup(*, task: ResearchTask, **kwargs: Any) -> WorkerResult:
        result = initial_verifier(task=task, **kwargs)
        return WorkerResult(
            result.consumed_message_ids,
            result.messages
            + (
                MessageDraft(
                    "followup_requested",
                    {
                        "objective": "Resolve the one material gap",
                        "reason_code": "material_gap",
                    },
                    input_message_ids=task.input_message_ids,
                ),
            ),
            result.usage,
        )

    def followup_scout(*, task: ResearchTask, **_: Any) -> WorkerResult:
        return WorkerResult(
            task.input_message_ids,
            (
                MessageDraft(
                    "query_proposed",
                    {
                        "query_id": "query-followup",
                        "query": "one bounded followup",
                        "purpose": "resolve_gap",
                    },
                    input_message_ids=task.input_message_ids,
                ),
            ),
            BudgetVector(search_attempts=1),
        )

    def gap_result(*, task: ResearchTask, **_: Any) -> WorkerResult:
        gap = GapRecord(
            gap_id=f"gap-{task.stage}",
            description="The bounded follow-up found no additional evidence.",
        )
        return WorkerResult(
            task.input_message_ids,
            (
                MessageDraft(
                    "gap_identified",
                    {"gap": gap.to_dict()},
                    input_message_ids=task.input_message_ids,
                ),
            ),
            BudgetVector(model_tokens=100),
        )

    scripts.update(
        {
            "verifier_initial": verifier_with_followup,
            "scout_followup": followup_scout,
            "analyst_followup": gap_result,
            "verifier_followup": gap_result,
        }
    )
    remaining_by_stage: list[tuple[str, float]] = []
    for stage, scripted in tuple(scripts.items()):
        assert callable(scripted)

        def timed_script(
            *,
            task: ResearchTask,
            deadline: float,
            _scripted: Any = scripted,
            **kwargs: Any,
        ) -> WorkerResult:
            remaining_by_stage.append((task.stage, deadline - monotonic()))
            result = _scripted(task=task, deadline=deadline, **kwargs)
            monotonic.advance(1.0)
            return result

        scripts[stage] = timed_script
    executor = ScriptedWorkerExecutor(scripts, capabilities=FULL_CAPABILITIES)
    coordinator = DeepResearchCoordinator(
        tmp_path.resolve(), executor=executor, monotonic=monotonic
    )
    request = ResearchRequest(
        mode="deep_research",
        idempotency_key="deep-followup",
        workspace_id="workspace-1",
        question="Use at most one follow-up",
        permissions=ResearchPermissions(
            allow_web_search=True,
            allow_external_model=True,
        ),
        budget=ResearchBudget(max_followups=2, wall_seconds=20),
    )
    run = coordinator.start(request, "owner")
    outcome = coordinator.execute(run.run_id, "owner")
    assert outcome.status == RunStatus.COMPLETED
    assert [call.task.stage for call in executor.calls].count("scout_followup") == 1
    assert [call.task.stage for call in executor.calls].count("analyst_followup") == 1
    assert [call.task.stage for call in executor.calls].count("verifier_followup") == 1
    assert outcome.used.followups == 1
    assert {call.deadline for call in executor.calls} == {120.0}
    assert remaining_by_stage == [
        ("strategy", 20.0),
        ("scout_initial", 19.0),
        ("analyst_initial", 18.0),
        ("verifier_initial", 17.0),
        ("scout_followup", 16.0),
        ("analyst_followup", 15.0),
        ("verifier_followup", 14.0),
        ("synthesis", 13.0),
    ]


def test_elapsed_run_deadline_cannot_reset_between_stages(tmp_path: Path) -> None:
    monotonic = _ManualMonotonic(100.0)
    scripts = _deep_scripts()
    strategy = scripts["strategy"]
    assert callable(strategy)

    def slow_strategy(
        *, task: ResearchTask, deadline: float, **kwargs: Any
    ) -> WorkerResult:
        result = strategy(task=task, deadline=deadline, **kwargs)
        monotonic.advance(3.0)
        return result

    scripts["strategy"] = slow_strategy
    executor = ScriptedWorkerExecutor(scripts, capabilities=FULL_CAPABILITIES)
    coordinator = DeepResearchCoordinator(
        tmp_path.resolve(), executor=executor, monotonic=monotonic
    )
    request = ResearchRequest(
        mode="deep_research",
        idempotency_key="deep-deadline",
        workspace_id="workspace-1",
        question="Can later stages reset the wall-time budget?",
        permissions=ResearchPermissions(
            allow_web_search=True,
            allow_external_model=True,
        ),
        budget=ResearchBudget(wall_seconds=2),
    )
    run = coordinator.start(request, "owner")

    outcome = coordinator.execute(run.run_id, "owner")

    assert outcome.status == RunStatus.PARTIAL
    assert outcome.reason_code == "budget_exhausted"
    assert [call.task.stage for call in executor.calls] == ["strategy"]
    assert executor.calls[0].deadline == 102.0


def test_worker_claiming_wrong_upstream_ids_fails_closed(tmp_path: Path) -> None:
    executor = ScriptedWorkerExecutor(
        {
            "quick_scout": WorkerResult(
                consumed_message_ids=("fabricated-message",),
                messages=(),
            )
        },
        capabilities=ResearchCapabilities(
            search_configured=True,
            search_operational=True,
        ),
    )
    coordinator = DeepResearchCoordinator(tmp_path.resolve(), executor=executor)
    run = coordinator.start(_quick_request(key="wrong-input"), "owner")
    outcome = coordinator.execute(run.run_id, "owner")
    assert outcome.status == RunStatus.FAILED
    assert outcome.reason_code == "worker_contract_failed"
    assert outcome.used.search_attempts == 3


def test_quick_mode_is_one_scout_and_public_events_redact_private_values(
    tmp_path: Path,
) -> None:
    def quick(*, task: ResearchTask, **_: Any) -> WorkerResult:
        return _query_result(task)

    executor = ScriptedWorkerExecutor(
        {"quick_scout": quick},
        capabilities=ResearchCapabilities(
            search_configured=True,
            search_operational=True,
        ),
    )
    coordinator = DeepResearchCoordinator(tmp_path.resolve(), executor=executor)
    secret = "private-question-needle"
    run = coordinator.start(_quick_request(question=secret), "owner-secret")
    outcome = coordinator.execute(run.run_id, "owner-secret")
    assert outcome.status == RunStatus.COMPLETED
    assert [call.task.role for call in executor.calls] == [WorkerRole.SOURCE_SCOUT]
    public_wire = canonical_json(
        [event.to_dict() for event in coordinator.list_public_events(run.run_id, "owner-secret")]
    )
    assert secret not in public_wire
    assert "# Source scout" not in public_wire
    assert "bounded research" not in public_wire


def test_idempotency_is_request_exact_and_principal_owned(tmp_path: Path) -> None:
    executor = ScriptedWorkerExecutor(
        {},
        capabilities=ResearchCapabilities(
            search_configured=True,
            search_operational=True,
        ),
    )
    coordinator = DeepResearchCoordinator(tmp_path.resolve(), executor=executor)
    first = coordinator.start(_quick_request(), "owner-a")
    assert coordinator.start(_quick_request(), "owner-a").run_id == first.run_id
    with pytest.raises(ResearchRunConflict):
        coordinator.start(_quick_request(question="different"), "owner-a")
    second = coordinator.start(_quick_request(), "owner-b")
    assert second.run_id != first.run_id
    with pytest.raises(ResearchAuthorizationError):
        coordinator.get_run(first.run_id, "owner-b")


def test_budget_and_permission_stops_happen_before_executor(tmp_path: Path) -> None:
    capabilities = ResearchCapabilities(
        search_configured=True,
        search_operational=True,
    )
    budget_executor = ScriptedWorkerExecutor({}, capabilities=capabilities)
    budget_coordinator = DeepResearchCoordinator(
        (tmp_path / "budget").resolve(), executor=budget_executor
    )
    run = budget_coordinator.start(
        _quick_request(budget=ResearchBudget(max_messages=1)), "owner"
    )
    outcome = budget_coordinator.execute(run.run_id, "owner")
    assert outcome.status == RunStatus.PARTIAL
    assert outcome.reason_code == "budget_exhausted"
    assert budget_executor.calls == ()

    permission_executor = ScriptedWorkerExecutor({}, capabilities=capabilities)
    permission_coordinator = DeepResearchCoordinator(
        (tmp_path / "permission").resolve(), executor=permission_executor
    )
    request = ResearchRequest(
        mode="quick_search",
        idempotency_key="permission-1",
        workspace_id="workspace-1",
        question="No network authority",
    )
    run = permission_coordinator.start(request, "owner")
    outcome = permission_coordinator.execute(run.run_id, "owner")
    assert outcome.status == RunStatus.UNAVAILABLE
    assert outcome.reason_code == "web_search_not_permitted"
    assert permission_executor.calls == ()


def test_created_dispatch_crash_is_recovered_and_resumed_in_new_epoch(
    tmp_path: Path,
) -> None:
    def quick(*, task: ResearchTask, **_: Any) -> WorkerResult:
        return _query_result(task)

    executor = ScriptedWorkerExecutor(
        {"quick_scout": quick},
        capabilities=ResearchCapabilities(
            search_configured=True,
            search_operational=True,
        ),
    )
    first_process = DeepResearchCoordinator(tmp_path.resolve(), executor=executor)
    created = first_process.start(_quick_request(key="dispatch-crash"), "owner")
    restarted = DeepResearchCoordinator(tmp_path.resolve(), executor=executor)
    recovered = restarted.recover_active()
    assert len(recovered) == 1
    assert recovered[0].run_id == created.run_id
    assert recovered[0].status == RunStatus.INTERRUPTED
    assert recovered[0].reason_code == "dispatch_recovery"
    outcome = restarted.resume(created.run_id, "owner")
    assert outcome.status == RunStatus.COMPLETED
    assert outcome.epoch == 1
    assert len(executor.calls) == 1


def test_unstarted_run_can_be_canceled_without_claiming_execution(
    tmp_path: Path,
) -> None:
    executor = ScriptedWorkerExecutor(
        {},
        capabilities=ResearchCapabilities(
            search_configured=True,
            search_operational=True,
        ),
    )
    coordinator = DeepResearchCoordinator(tmp_path.resolve(), executor=executor)
    created = coordinator.start(_quick_request(key="cancel-before-dispatch"), "owner")

    canceled = coordinator.cancel_unstarted(created.run_id, "owner")

    assert canceled.status == RunStatus.CANCELED
    assert canceled.reason_code == "canceled_before_dispatch"
    assert coordinator.report(created.run_id, "owner") is not None
    assert executor.calls == ()


def test_one_escaped_run_can_be_recovered_without_scanning_other_runs(
    tmp_path: Path,
) -> None:
    executor = ScriptedWorkerExecutor(
        {},
        capabilities=ResearchCapabilities(
            search_configured=True,
            search_operational=True,
        ),
    )
    coordinator = DeepResearchCoordinator(tmp_path.resolve(), executor=executor)
    escaped = coordinator.start(_quick_request(key="escaped-run"), "owner")
    untouched = coordinator.start(_quick_request(key="untouched-run"), "owner")

    recovered = coordinator.recover_run(escaped.run_id, "owner")

    assert recovered.status == RunStatus.INTERRUPTED
    assert recovered.reason_code == "executor_failure"
    assert coordinator.get_run(untouched.run_id, "owner").status == RunStatus.CREATED


def _inject_crashed_operation(
    coordinator: DeepResearchCoordinator,
    run_id: str,
    *,
    invoked: bool,
) -> None:
    state = coordinator._load(run_id)
    reservation = BudgetVector(search_attempts=3, messages=16)
    task = ResearchTask(
        task_id="task-e00-001",
        run_id=run_id,
        epoch=0,
        stage="quick_scout",
        role="source_scout",
        worker_id="worker-source_scout",
        objective="crash window",
        depth=0,
        input_message_ids=(),
        reservation=reservation,
        prompt_suite=state.prompt_suite,
    )
    coordinator._append(
        run_id, 0, "execution_claimed", {"execution_id": "execution-crashed"}
    )
    coordinator._append(
        run_id,
        0,
        "task_assigned",
        {"operation_id": "operation-e00-001", "task": task.to_dict()},
    )
    coordinator._append(
        run_id,
        0,
        "operation_reserved",
        {
            "operation_id": "operation-e00-001",
            "task": task.to_dict(),
            "reservation": reservation.to_dict(),
        },
    )
    if invoked:
        coordinator._append(
            run_id,
            0,
            "operation_invoked",
            {"operation_id": "operation-e00-001", "task_id": task.task_id},
        )


@pytest.mark.parametrize("invoked", [False, True])
def test_recovery_releases_safe_reservation_but_never_retries_indeterminate_call(
    tmp_path: Path, invoked: bool
) -> None:
    scripts: dict[str, Any] = {}
    if not invoked:
        scripts["quick_scout"] = lambda *, task, **_: _query_result(task)
    executor = ScriptedWorkerExecutor(
        scripts,
        capabilities=ResearchCapabilities(
            search_configured=True,
            search_operational=True,
        ),
    )
    root = (tmp_path / ("invoked" if invoked else "reserved")).resolve()
    coordinator = DeepResearchCoordinator(root, executor=executor)
    created = coordinator.start(_quick_request(key=f"crash-{invoked}"), "owner")
    _inject_crashed_operation(coordinator, created.run_id, invoked=invoked)
    restarted = DeepResearchCoordinator(root, executor=executor)
    recovered = restarted.recover_active()[0]
    assert recovered.status == RunStatus.INTERRUPTED
    assert recovered.reserved == BudgetVector()
    if invoked:
        assert recovered.used.search_attempts == 3
    else:
        assert recovered.used == BudgetVector()
    outcome = restarted.resume(created.run_id, "owner")
    if invoked:
        assert outcome.status == RunStatus.PARTIAL
        assert outcome.reason_code == "indeterminate_operation"
        assert executor.calls == ()
    else:
        assert outcome.status == RunStatus.COMPLETED
        assert len(executor.calls) == 1


class _BlockingExecutor:
    def __init__(self, *, cooperative: bool) -> None:
        self.cooperative = cooperative
        self.called = threading.Event()
        self.release = threading.Event()

    def capabilities(self) -> ResearchCapabilities:
        return ResearchCapabilities(search_configured=True, search_operational=True)

    def execute(self, task: ResearchTask, *, cancel: Any, **_: Any) -> WorkerResult:
        self.called.set()
        if self.cooperative:
            assert cancel.wait(5)
        else:
            assert self.release.wait(5)
        return _query_result(task)


@pytest.mark.parametrize(
    ("cooperative", "expected_status", "expected_reason"),
    [
        (True, RunStatus.CANCELED, "canceled_by_owner"),
        (False, RunStatus.FAILED, "cancellation_failed"),
    ],
)
def test_cancellation_requires_quiescence_or_fails_closed(
    tmp_path: Path,
    cooperative: bool,
    expected_status: RunStatus,
    expected_reason: str,
) -> None:
    executor = _BlockingExecutor(cooperative=cooperative)
    coordinator = DeepResearchCoordinator(
        (tmp_path / str(cooperative)).resolve(), executor=executor
    )
    created = coordinator.start(_quick_request(key=f"cancel-{cooperative}"), "owner")
    failures: list[BaseException] = []

    def run() -> None:
        try:
            coordinator.execute(created.run_id, "owner")
        except BaseException as exc:  # pragma: no cover - assertion reports the value
            failures.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    assert executor.called.wait(2)
    outcome = coordinator.cancel(
        created.run_id,
        "owner",
        timeout_seconds=2 if cooperative else 0,
    )
    assert outcome.status == expected_status
    assert outcome.reason_code == expected_reason
    if not cooperative:
        executor.release.set()
    thread.join(2)
    assert not thread.is_alive()
    assert failures == []
