from __future__ import annotations

from pathlib import Path

import pytest

from agent_orchestrator.research_documents import (
    BoundedDocumentGovernor,
    ContainedPDFProcessRunner,
)
from cad_runner.containment import (
    ContainedProcessResult,
    ContainmentCapabilities,
    ContainmentUnavailable,
)
from research_tools.document_contracts import DocumentSourceKind
from research_tools.document_parser import BoundedProcessRequest
from research_tools.document_service import DocumentReservationFailure


def _capabilities(
    *,
    recipe_strong: bool,
    document_strong: bool,
) -> ContainmentCapabilities:
    return ContainmentCapabilities(
        platform="FixtureOS",
        backend="fixture-sandbox",
        resource_limits=True,
        network_enforced=True,
        filesystem_write_enforced=True,
        process_limit_enforced=recipe_strong or document_strong,
        strong_untrusted=recipe_strong,
        strong_untrusted_document=document_strong,
    )


def _request(root: Path) -> BoundedProcessRequest:
    return BoundedProcessRequest(
        argv=("/usr/bin/python3", "-m", "research_tools._pdf_worker"),
        cwd=root,
        readable_paths=(root,),
        writable_paths=(),
        environment=(("LANG", "C.UTF-8"),),
        timeout_seconds=4,
        cpu_seconds=2,
        memory_bytes=64 * 1024 * 1024,
        output_bytes=1024 * 1024,
        open_files=16,
        process_count=1,
    )


class _NotCanceled:
    def is_cancelled(self) -> bool:
        return False


def test_pdf_runner_projects_every_containment_obligation(tmp_path: Path) -> None:
    calls: list[tuple[tuple[str, ...], dict]] = []
    times = iter((10.0, 10.125))

    def contained(command, **kwargs):
        calls.append((tuple(command), kwargs))
        return ContainedProcessResult(
            returncode=0,
            stdout='{"status":"ok"}',
            stderr="",
            timed_out=False,
            backend="fixture-sandbox",
        )

    runner = ContainedPDFProcessRunner(
        capabilities=_capabilities(recipe_strong=False, document_strong=True),
        runner=contained,
        monotonic=lambda: next(times),
    )
    result = runner.run(
        _request(tmp_path),
        cancel=_NotCanceled(),
        deadline=10.2,
    )

    assert runner.operational is True
    assert result.returncode == 0
    assert result.duration_ms == 125
    command, kwargs = calls[0]
    assert command[:2] == ("/usr/bin/python3", "-m")
    assert kwargs["timeout_s"] == 4.0
    assert kwargs["deadline"] == 10.2
    assert kwargs["writable_paths"] == ()
    assert kwargs["readable_paths"] == (tmp_path,)
    assert kwargs["trust_mode"] == "untrusted_document"
    runtime_paths = kwargs["runtime_readable_paths"]
    assert len(runtime_paths) == 1
    assert runtime_paths[0].name == "research_tools"
    assert kwargs["limits"].process_count == 1
    assert kwargs["limits"].output_bytes == 1024 * 1024
    assert kwargs["env"] == {"LANG": "C.UTF-8"}
    assert callable(kwargs["cancel_probe"])
    assert callable(kwargs["monotonic"])


def test_pdf_runner_fails_closed_without_strong_untrusted_containment(
    tmp_path: Path,
) -> None:
    called = False

    def contained(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("uncontained parser must not launch")

    runner = ContainedPDFProcessRunner(
        capabilities=_capabilities(recipe_strong=True, document_strong=False),
        runner=contained,
    )

    with pytest.raises(ContainmentUnavailable):
        runner.run(_request(tmp_path), cancel=None, deadline=None)

    assert runner.operational is False
    assert called is False


def test_document_governor_holds_capacity_and_rejects_duplicate_or_overload() -> None:
    governor = BoundedDocumentGovernor(max_active=1, monotonic=lambda: 1.0)
    first = governor.reserve(
        "document-op-1",
        source_kind=DocumentSourceKind.LOCAL_ATTACHMENT,
        deadline=2.0,
    )

    with first:
        with pytest.raises(DocumentReservationFailure) as duplicate:
            governor.reserve(
                "document-op-1",
                source_kind=DocumentSourceKind.LOCAL_ATTACHMENT,
                deadline=2.0,
            )
        with pytest.raises(DocumentReservationFailure) as overload:
            governor.reserve(
                "document-op-2",
                source_kind=DocumentSourceKind.REMOTE,
                deadline=2.0,
            )

    assert duplicate.value.issue.retryable is False
    assert overload.value.issue.retryable is True
    with governor.reserve(
        "document-op-2",
        source_kind=DocumentSourceKind.REMOTE,
        deadline=2.0,
    ):
        pass


def test_document_governor_rejects_elapsed_deadline_without_taking_capacity() -> None:
    governor = BoundedDocumentGovernor(max_active=1, monotonic=lambda: 5.0)

    with pytest.raises(DocumentReservationFailure) as elapsed:
        governor.reserve(
            "document-op-1",
            source_kind=DocumentSourceKind.REMOTE,
            deadline=5.0,
        )

    assert elapsed.value.issue.retryable is True
    with governor.reserve(
        "document-op-2",
        source_kind=DocumentSourceKind.REMOTE,
        deadline=6.0,
    ):
        pass
