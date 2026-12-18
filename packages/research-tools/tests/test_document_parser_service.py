from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from research_tools.document_acquisition import SafeDocumentAcquirer
from research_tools.document_chunks import citation_for_chunk, validate_citation
from research_tools.document_contracts import (
    DocumentIssueCode,
    DocumentLimits,
    DocumentOutcomeStatus,
    DocumentPermissions,
    DocumentRequest,
    LocalAttachmentSource,
    NetworkPermission,
    OCRMode,
    OCRStatus,
    RemoteDocumentSource,
)
from research_tools.document_parser import PypdfDocumentParser
from research_tools.document_service import DocumentService

from pdf_fixtures import TrustedFixtureRunner, make_password_pdf, make_pdf


class Reservation:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def __enter__(self) -> None:
        self.events.append("reservation-enter")

    def __exit__(self, _type, _value, _traceback) -> None:
        self.events.append("reservation-exit")


class Governor:
    operational = True
    backend = "test-capacity-governor"

    def __init__(self, events: list[str] | None = None) -> None:
        self.events = events if events is not None else []
        self.reservations: list[tuple[str, object, float]] = []

    def reserve(self, operation_id: str, *, source_kind, deadline: float) -> Reservation:
        self.events.append("reserve")
        self.reservations.append((operation_id, source_kind, deadline))
        return Reservation(self.events)


class RecordingAcquirer(SafeDocumentAcquirer):
    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self.events = events
        self.last_path: Path | None = None
        self.last_stage_dir: Path | None = None

    def stage_local(self, *args, **kwargs):
        self.events.append("acquire")
        handle = super().stage_local(*args, **kwargs)
        self.last_path = handle.path
        self.last_stage_dir = handle.stage_dir
        return handle


class InactiveRunner:
    operational = False
    backend = "missing-containment"

    def __init__(self) -> None:
        self.calls = 0

    def run(self, *_args, **_kwargs):
        self.calls += 1
        raise AssertionError("inactive runner must never execute")


class CountingAcquirer:
    remote_available = True

    def __init__(self) -> None:
        self.calls = 0

    def acquire_remote(self, *_args, **_kwargs):
        self.calls += 1
        raise AssertionError("parser preflight must prevent remote acquisition")

    def stage_local(self, *_args, **_kwargs):
        self.calls += 1
        raise AssertionError("parser preflight must prevent local staging")


class Canceled:
    def is_cancelled(self) -> bool:
        return True


def _source(body: bytes, attachment_id: str = "attachment-1") -> LocalAttachmentSource:
    return LocalAttachmentSource(
        attachment_id,
        "opaque-owner-capability",
        "fixture.pdf",
        hashlib.sha256(body).hexdigest(),
        body,
    )


def _parser(runner: TrustedFixtureRunner | InactiveRunner) -> PypdfDocumentParser:
    return PypdfDocumentParser(
        runner,
        python_executable=sys.executable,
        parser_version="6.14.2",
    )


def _parse_bytes(
    body: bytes, *, limits: DocumentLimits | None = None, ocr_mode=OCRMode.IF_AVAILABLE
):
    runner = TrustedFixtureRunner()
    parser = _parser(runner)
    acquirer = SafeDocumentAcquirer()
    with acquirer.stage_local(_source(body), limits or DocumentLimits()) as handle:
        outcome = parser.parse(
            handle.path,
            handle.provenance,
            limits or DocumentLimits(),
            ocr_mode=ocr_mode,
        )
    return outcome, runner


def test_fixture_corpus_is_deterministic() -> None:
    assert make_pdf(("page one", "page two"), active_content=True) == make_pdf(
        ("page one", "page two"), active_content=True
    )
    assert make_password_pdf() == make_password_pdf()


def test_parser_extracts_physical_pages_table_text_and_security_flags() -> None:
    body = make_pdf(
        ("Page one engineering note", "Part | Qty | Length\nBracket | 4 | 12.5 mm"),
        title="Shared engineering title",
        active_content=True,
    )
    outcome, runner = _parse_bytes(body)

    assert outcome.status is DocumentOutcomeStatus.COMPLETE
    assert outcome.document is not None
    assert outcome.document.page_count == 2
    assert outcome.document.pages[0].page_number == 1
    assert "Bracket | 4 | 12.5 mm" in outcome.document.pages[1].text
    assert outcome.document.title == "Shared engineering title"
    assert outcome.document.security_flags == ("open_action",)
    assert {chunk.page_start for chunk in outcome.document.chunks} == {1, 2}
    citation = citation_for_chunk(outcome.document, outcome.document.chunks[-1].chunk_id)
    validate_citation(outcome.document, citation)
    assert json.loads(json.dumps(outcome.document.to_dict()))["page_count"] == 2

    request = runner.requests[0]
    assert request.argv[:3] == (sys.executable, "-m", "research_tools._pdf_worker")
    assert request.cwd == request.readable_paths[0]
    assert request.writable_paths == ()
    assert request.network_allowed is False
    assert request.kill_process_tree is True
    assert request.process_count == 1
    assert dict(request.environment) == {
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def test_parser_preserves_unicode_hyphenation_and_bounded_column_layout() -> None:
    unicode_body = make_pdf(("Café tolerance 5 µm\nhyphen-\nation",))
    unicode_outcome, _runner = _parse_bytes(unicode_body)
    assert unicode_outcome.document is not None
    assert unicode_outcome.document.pages[0].text == "Café tolerance 5 µm\nhyphen-\nation"

    columns_body = make_pdf(
        (None,),
        column_pages={1: ("Left A\nLeft B", "Right A\nRight B")},
    )
    columns_outcome, _runner = _parse_bytes(columns_body)
    assert columns_outcome.document is not None
    text = columns_outcome.document.pages[0].text
    assert text.index("Left A") < text.index("Right A")
    assert "Left B" in text and "Right B" in text


@pytest.mark.parametrize(
    ("body", "limits", "code"),
    [
        (make_password_pdf(), DocumentLimits(), DocumentIssueCode.PASSWORD_PROTECTED),
        (make_pdf()[:-7], DocumentLimits(), DocumentIssueCode.TRUNCATED),
        (b"%PDF-1.4\nnot-a-pdf\n%%EOF\n", DocumentLimits(), DocumentIssueCode.MALFORMED),
        (
            make_pdf(("one", "two", "three")),
            DocumentLimits(max_pages=2),
            DocumentIssueCode.PAGE_LIMIT,
        ),
    ],
)
def test_parser_classifies_hostile_or_unsupported_pdf(body, limits, code) -> None:
    outcome, _runner = _parse_bytes(body, limits=limits)
    assert outcome.status is DocumentOutcomeStatus.FAILED
    assert outcome.document is None
    assert outcome.issues[0].code is code


def test_image_only_page_reports_truthful_ocr_unavailability() -> None:
    body = make_pdf((None,), image_pages=frozenset({1}))
    outcome, _runner = _parse_bytes(body, ocr_mode=OCRMode.IF_AVAILABLE)

    assert outcome.status is DocumentOutcomeStatus.UNAVAILABLE
    assert outcome.document is not None
    page = outcome.document.pages[0]
    assert page.page_number == 1
    assert page.text == ""
    assert page.image_count == 1
    assert page.ocr.status is OCRStatus.UNAVAILABLE
    assert {issue.code for issue in outcome.issues} == {
        DocumentIssueCode.NO_TEXT,
        DocumentIssueCode.OCR_UNAVAILABLE,
    }


def test_ocr_required_preserves_embedded_text_as_partial() -> None:
    body = make_pdf(("useful embedded text", None), image_pages=frozenset({2}))
    outcome, _runner = _parse_bytes(body, ocr_mode=OCRMode.REQUIRED)

    assert outcome.status is DocumentOutcomeStatus.PARTIAL
    assert outcome.document is not None
    assert outcome.document.pages[0].text == "useful embedded text"
    assert outcome.document.pages[1].ocr.status is OCRStatus.UNAVAILABLE


def test_chunk_output_bound_is_reported_at_chunk_stage() -> None:
    body = make_pdf(("word " * 180,))
    limits = DocumentLimits(max_chunks=1, chunk_chars=256, chunk_overlap_chars=32)
    outcome, _runner = _parse_bytes(body, limits=limits)

    assert outcome.status is DocumentOutcomeStatus.FAILED
    assert outcome.issues[0].code is DocumentIssueCode.OUTPUT_LIMIT
    assert outcome.issues[0].stage.value == "chunk"


def test_service_reserves_before_staging_or_parsing_and_cleans_private_bytes() -> None:
    events: list[str] = []
    body = make_pdf(("service page",))
    runner = TrustedFixtureRunner(events)
    acquirer = RecordingAcquirer(events)
    governor = Governor(events)
    service = DocumentService(acquirer, _parser(runner), governor)
    outcome = service.read(DocumentRequest("document-op-1", _source(body)))

    assert outcome.status is DocumentOutcomeStatus.COMPLETE
    assert events == ["reserve", "reservation-enter", "acquire", "parser", "reservation-exit"]
    assert acquirer.last_path is not None and not acquirer.last_path.exists()
    assert acquirer.last_stage_dir is not None and not acquirer.last_stage_dir.exists()
    assert outcome.usage.fetched_bytes == len(body)
    assert governor.reservations[0][0] == "document-op-1"
    assert runner.deadlines[0] == governor.reservations[0][2]


def test_capabilities_distinguish_dependency_configuration_from_operation() -> None:
    inactive = InactiveRunner()
    acquirer = CountingAcquirer()
    service = DocumentService(acquirer, _parser(inactive), Governor())
    capabilities = service.capabilities()

    assert capabilities.pdf_parser_dependency_configured is True
    assert capabilities.bounded_process_runner_configured is True
    assert capabilities.bounded_process_runner_operational is False
    assert capabilities.pdf_parser_operational is False
    assert capabilities.document_read_operational is False
    assert "network-denied" in " ".join(capabilities.limitations)

    inactive.operational = True
    refreshed = service.capabilities()
    assert refreshed.bounded_process_runner_operational is True
    assert refreshed.pdf_parser_operational is True


def test_parser_unavailable_preflight_spends_no_remote_bytes() -> None:
    inactive = InactiveRunner()
    acquirer = CountingAcquirer()
    governor = Governor()
    service = DocumentService(acquirer, _parser(inactive), governor)
    request = DocumentRequest(
        "document-op-preflight",
        RemoteDocumentSource("https://docs.example/paper.pdf"),
        DocumentPermissions(network=NetworkPermission.EXPLICIT_PUBLIC_HTTPS),
    )
    outcome = service.read(request)

    assert outcome.status is DocumentOutcomeStatus.UNAVAILABLE
    assert outcome.issues[0].code is DocumentIssueCode.PARSER_UNAVAILABLE
    assert outcome.usage.fetched_bytes == 0
    assert acquirer.calls == 0
    assert governor.reservations == []
    assert inactive.calls == 0


def test_canceled_and_expired_service_reads_do_not_reserve_capacity() -> None:
    body = make_pdf()
    governor = Governor()
    service = DocumentService(
        SafeDocumentAcquirer(), _parser(TrustedFixtureRunner()), governor, monotonic=lambda: 10.0
    )
    request = DocumentRequest("document-op-cancel", _source(body))

    canceled = service.read(request, cancel=Canceled())
    expired = service.read(request, deadline=10.0)

    assert canceled.status is DocumentOutcomeStatus.CANCELED
    assert expired.status is DocumentOutcomeStatus.FAILED
    assert expired.issues[0].code is DocumentIssueCode.DEADLINE_EXCEEDED
    assert governor.reservations == []


def test_same_title_different_bytes_remain_distinct_documents() -> None:
    first_body = make_pdf(("first body",), title="Same title")
    second_body = make_pdf(("second body",), title="Same title")
    first, _ = _parse_bytes(first_body)
    second, _ = _parse_bytes(second_body)

    assert first.document is not None and second.document is not None
    assert first.document.title == second.document.title == "Same title"
    assert first.document.provenance.document_sha256 != second.document.provenance.document_sha256
    assert first.document.chunks[0].chunk_id != second.document.chunks[0].chunk_id
