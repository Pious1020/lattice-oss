from __future__ import annotations

import hashlib
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

import pytest

from research_tools.document_acquisition import (
    DocumentAcquisitionFailure,
    SafeDocumentAcquirer,
)
from research_tools.document_contracts import (
    DocumentIssueCode,
    DocumentLimits,
    DocumentOutcomeStatus,
    DocumentSourceKind,
    LocalAttachmentSource,
    OCRMode,
    RemoteDocumentSource,
)
from research_tools.document_chunks import citation_for_chunk, validate_citation
from research_tools.document_parser import PypdfDocumentParser

from pdf_fixtures import TrustedFixtureRunner, make_pdf


PUBLIC_A = "93.184.216.34"
PUBLIC_B = "1.1.1.1"


class FakeResolver:
    def __init__(self, responses: Mapping[str, Sequence[Sequence[str]] | Sequence[str]]) -> None:
        self.responses = dict(responses)
        self.calls: list[tuple[str, int, float]] = []

    def __call__(self, host: str, port: int, timeout: float) -> Sequence[str]:
        self.calls.append((host, port, timeout))
        configured = self.responses[host]
        if configured and isinstance(configured[0], (list, tuple)):  # type: ignore[index]
            sequence = configured  # type: ignore[assignment]
            index = min(sum(call[0] == host for call in self.calls) - 1, len(sequence) - 1)
            return sequence[index]  # type: ignore[return-value]
        return configured  # type: ignore[return-value]


class FakeResponse:
    def __init__(self, status: int, headers: Mapping[str, str], body: bytes = b"") -> None:
        self.status = status
        self.headers = dict(headers)
        self._chunks = [body[index : index + 8192] for index in range(0, len(body), 8192)]

    def read(self, _amount: int = -1) -> bytes:
        return self._chunks.pop(0) if self._chunks else b""


class FakeConnection:
    def __init__(self, peer: str, response: FakeResponse) -> None:
        self._peer = peer
        self.response = response
        self.requests: list[tuple[str, str, Mapping[str, str]]] = []
        self.read_timeouts: list[float] = []
        self.closed = False

    @property
    def connected_ip(self) -> str:
        return self._peer

    def request(self, method: str, target: str, *, headers: Mapping[str, str]) -> None:
        self.requests.append((method, target, dict(headers)))

    def getresponse(self) -> FakeResponse:
        return self.response

    def set_read_timeout(self, timeout_seconds: float) -> None:
        self.read_timeouts.append(timeout_seconds)

    def close(self) -> None:
        self.closed = True


class FakeConnector:
    def __init__(self, responses: Sequence[FakeResponse], *, peer: str | None = None) -> None:
        self.responses = list(responses)
        self.peer = peer
        self.calls: list[tuple[str, str, float]] = []
        self.connections: list[FakeConnection] = []
        self.fail_addresses: set[str] = set()

    def __call__(self, host: str, address: str, timeout: float) -> FakeConnection:
        self.calls.append((host, address, timeout))
        if address in self.fail_addresses:
            raise OSError("fixture connection failure")
        connection = FakeConnection(self.peer or address, self.responses.pop(0))
        self.connections.append(connection)
        return connection


def _acquirer(resolver: FakeResolver, connector: FakeConnector) -> SafeDocumentAcquirer:
    return SafeDocumentAcquirer(
        resolver=resolver,
        connector=connector,
        clock=lambda: datetime(2026, 7, 18, 12, tzinfo=UTC),
    )


def _pdf_response(body: bytes, **headers: str) -> FakeResponse:
    values = {
        "Content-Type": "application/pdf",
        "Content-Length": str(len(body)),
    }
    values.update(headers)
    return FakeResponse(200, values, body)


def test_local_attachment_is_zero_network_path_free_and_owner_opaque() -> None:
    body = make_pdf()

    def forbidden_connector(_host: str, _address: str, _timeout: float):
        raise AssertionError("local attachment attempted network access")

    acquirer = SafeDocumentAcquirer(connector=forbidden_connector)
    source = LocalAttachmentSource(
        "owned-attachment",
        "opaque-owner-token",
        "paper.pdf",
        hashlib.sha256(body).hexdigest(),
        body,
    )
    handle = acquirer.stage_local(source, DocumentLimits())
    path = handle.path
    stage_dir = handle.stage_dir
    assert path.read_bytes() == body
    assert handle.provenance.source.kind is DocumentSourceKind.LOCAL_ATTACHMENT
    public = handle.provenance.to_dict()
    assert "opaque-owner-token" not in repr(public)
    assert "path" not in repr(public).casefold()
    handle.close()
    assert not path.exists()
    assert not stage_dir.exists()


def test_remote_acquisition_hashes_exact_identity_encoded_bytes() -> None:
    body = make_pdf(("remote exact bytes",))
    resolver = FakeResolver({"docs.example": (PUBLIC_A,)})
    connector = FakeConnector([_pdf_response(body)])
    handle = _acquirer(resolver, connector).acquire_remote(
        RemoteDocumentSource("https://docs.example/paper.pdf", title_hint="Paper"),
        DocumentLimits(),
    )
    try:
        assert handle.path.read_bytes() == body
        assert handle.provenance.document_sha256 == hashlib.sha256(body).hexdigest()
        assert handle.provenance.source.requested_url == "https://docs.example/paper.pdf"
        _, target, headers = connector.connections[0].requests[0]
        assert target == "/paper.pdf"
        assert headers["Accept-Encoding"] == "identity"
        assert "Authorization" not in headers
        assert len(resolver.calls) == 3  # before request, after headers, after body
    finally:
        handle.close()


def test_public_pdf_transport_to_page_citation_preserves_exact_provenance() -> None:
    body = make_pdf(("first page", "The admitted limit is 42 N."), title="Exact paper")
    resolver = FakeResolver({"docs.example": (PUBLIC_A,)})
    connector = FakeConnector([_pdf_response(body)])
    handle = _acquirer(resolver, connector).acquire_remote(
        RemoteDocumentSource(
            "https://docs.example/paper.pdf",
            title_hint="Exact paper",
            discovery_result_id="search-result-exact-paper",
        ),
        DocumentLimits(),
    )
    try:
        parser = PypdfDocumentParser(
            TrustedFixtureRunner(),
            python_executable=sys.executable,
            parser_version="6.14.2",
        )
        outcome = parser.parse(
            handle.path,
            handle.provenance,
            DocumentLimits(),
            ocr_mode=OCRMode.IF_AVAILABLE,
        )

        assert outcome.status is DocumentOutcomeStatus.COMPLETE
        assert outcome.document is not None
        document = outcome.document
        assert document.provenance.document_sha256 == hashlib.sha256(body).hexdigest()
        assert document.provenance.source.final_url == "https://docs.example/paper.pdf"
        assert document.provenance.source.discovery_result_id == (
            "search-result-exact-paper"
        )
        page_two = next(chunk for chunk in document.chunks if chunk.page_start == 2)
        citation = citation_for_chunk(document, page_two.chunk_id)
        validate_citation(document, citation)
        assert citation.document_sha256 == hashlib.sha256(body).hexdigest()
        assert citation.page_number == 2
        assert citation.extracted_excerpt == "The admitted limit is 42 N."
        assert citation.page_text_sha256 == document.pages[1].text_sha256
        assert citation.chunk_sha256 == page_two.chunk_sha256
    finally:
        handle.close()


def test_unverified_landing_metadata_never_vetoes_or_drives_acquisition() -> None:
    body = make_pdf()
    resolver = FakeResolver({"docs.example": (PUBLIC_A,)})
    connector = FakeConnector([_pdf_response(body)])
    handle = _acquirer(resolver, connector).acquire_remote(
        RemoteDocumentSource(
            "https://docs.example/paper.pdf",
            landing_url="http://127.0.0.1/unverified-landing",
        ),
        DocumentLimits(),
    )
    try:
        assert handle.provenance.source.final_url == "https://docs.example/paper.pdf"
        assert handle.provenance.source.landing_url is None
        assert [call[0] for call in resolver.calls] == ["docs.example"] * 3
    finally:
        handle.close()


@pytest.mark.parametrize("value", ["+12", "1_2", "12.0", "１２", "99999999999"])
def test_content_length_requires_bounded_ascii_decimal(value: str) -> None:
    body = make_pdf()
    resolver = FakeResolver({"docs.example": (PUBLIC_A,)})
    connector = FakeConnector(
        [FakeResponse(200, {"Content-Type": "application/pdf", "Content-Length": value}, body)]
    )
    with pytest.raises(DocumentAcquisitionFailure) as raised:
        _acquirer(resolver, connector).acquire_remote(
            RemoteDocumentSource("https://docs.example/paper.pdf"),
            DocumentLimits(),
        )
    assert raised.value.issue.code is DocumentIssueCode.MIME_MISMATCH


def test_declared_body_truncation_is_typed() -> None:
    body = make_pdf()
    resolver = FakeResolver({"docs.example": (PUBLIC_A,)})
    connector = FakeConnector(
        [
            FakeResponse(
                200,
                {"Content-Type": "application/pdf", "Content-Length": str(len(body) + 4)},
                body,
            )
        ]
    )
    with pytest.raises(DocumentAcquisitionFailure) as raised:
        _acquirer(resolver, connector).acquire_remote(
            RemoteDocumentSource("https://docs.example/paper.pdf"),
            DocumentLimits(),
        )
    assert raised.value.issue.code is DocumentIssueCode.TRUNCATED
    assert raised.value.usage.fetched_bytes == len(body)


def test_mime_magic_extension_matrix_is_truthful() -> None:
    body = make_pdf()

    wrong_mime_resolver = FakeResolver({"docs.example": (PUBLIC_A,)})
    wrong_mime = FakeConnector(
        [
            FakeResponse(
                200,
                {"Content-Type": "text/plain", "Content-Length": str(len(body))},
                body,
            )
        ]
    )
    with pytest.raises(DocumentAcquisitionFailure) as mismatch:
        _acquirer(wrong_mime_resolver, wrong_mime).acquire_remote(
            RemoteDocumentSource("https://docs.example/not-a-pdf.txt"),
            DocumentLimits(),
        )
    assert mismatch.value.issue.code is DocumentIssueCode.MIME_MISMATCH

    html = b"<!doctype html><title>PDF landing page</title>"
    html_resolver = FakeResolver({"docs.example": (PUBLIC_A,)})
    html_connector = FakeConnector(
        [
            FakeResponse(
                200,
                {"Content-Type": "text/html", "Content-Length": str(len(html))},
                html,
            )
        ]
    )
    with pytest.raises(DocumentAcquisitionFailure) as landing:
        _acquirer(html_resolver, html_connector).acquire_remote(
            RemoteDocumentSource("https://docs.example/misleading.pdf"),
            DocumentLimits(),
        )
    assert landing.value.issue.code is DocumentIssueCode.HTML_LANDING_PAGE

    binary_resolver = FakeResolver({"docs.example": (PUBLIC_A,)})
    binary_connector = FakeConnector(
        [
            FakeResponse(
                200,
                {"Content-Type": "application/octet-stream", "Content-Length": str(len(body))},
                body,
            )
        ]
    )
    admitted = _acquirer(binary_resolver, binary_connector).acquire_remote(
        RemoteDocumentSource("https://docs.example/download"),
        DocumentLimits(),
    )
    try:
        assert admitted.provenance.mime.decision == "pdf_magic_binary"
        assert admitted.provenance.mime.warnings
    finally:
        admitted.close()


def test_declared_or_streaming_byte_limit_is_enforced() -> None:
    body = make_pdf()
    resolver = FakeResolver({"docs.example": (PUBLIC_A,)})
    connector = FakeConnector([_pdf_response(body)])
    with pytest.raises(DocumentAcquisitionFailure) as raised:
        _acquirer(resolver, connector).acquire_remote(
            RemoteDocumentSource("https://docs.example/paper.pdf"),
            DocumentLimits(max_download_bytes=len(body) - 1),
        )
    assert raised.value.issue.code is DocumentIssueCode.TOO_LARGE


def test_private_dns_and_unattested_peer_are_rejected() -> None:
    body = make_pdf()
    private_resolver = FakeResolver({"docs.example": ("127.0.0.1",)})
    with pytest.raises(DocumentAcquisitionFailure) as private:
        _acquirer(private_resolver, FakeConnector([])).acquire_remote(
            RemoteDocumentSource("https://docs.example/paper.pdf"),
            DocumentLimits(),
        )
    assert private.value.issue.code is DocumentIssueCode.DNS_FAILURE

    resolver = FakeResolver({"docs.example": (PUBLIC_A,)})
    connector = FakeConnector([_pdf_response(body)], peer=PUBLIC_B)
    with pytest.raises(DocumentAcquisitionFailure) as peer:
        _acquirer(resolver, connector).acquire_remote(
            RemoteDocumentSource("https://docs.example/paper.pdf"),
            DocumentLimits(),
        )
    assert peer.value.issue.code is DocumentIssueCode.DNS_REBINDING
    assert connector.connections[0].closed


def test_connector_retries_only_after_eager_connection_failure() -> None:
    body = make_pdf()
    resolver = FakeResolver({"docs.example": (PUBLIC_B, PUBLIC_A)})
    connector = FakeConnector([_pdf_response(body)])
    first_address = sorted((PUBLIC_A, PUBLIC_B))[0]
    connector.fail_addresses.add(first_address)
    handle = _acquirer(resolver, connector).acquire_remote(
        RemoteDocumentSource("https://docs.example/paper.pdf"),
        DocumentLimits(),
    )
    try:
        assert [call[1] for call in connector.calls] == sorted((PUBLIC_A, PUBLIC_B))
    finally:
        handle.close()


def test_manual_redirect_rejects_private_target() -> None:
    resolver = FakeResolver({"docs.example": (PUBLIC_A,)})
    connector = FakeConnector([FakeResponse(302, {"Location": "https://127.0.0.1/private.pdf"})])
    with pytest.raises(DocumentAcquisitionFailure) as raised:
        _acquirer(resolver, connector).acquire_remote(
            RemoteDocumentSource("https://docs.example/start"),
            DocumentLimits(),
        )
    assert raised.value.issue.code is DocumentIssueCode.INVALID_REDIRECT
    assert len(connector.calls) == 1


def test_dns_rebinding_after_body_is_rejected() -> None:
    body = make_pdf()
    resolver = FakeResolver({"docs.example": ((PUBLIC_A,), (PUBLIC_A,), (PUBLIC_B,))})
    connector = FakeConnector([_pdf_response(body)])
    with pytest.raises(DocumentAcquisitionFailure) as raised:
        _acquirer(resolver, connector).acquire_remote(
            RemoteDocumentSource("https://docs.example/paper.pdf"),
            DocumentLimits(),
        )
    assert raised.value.issue.code is DocumentIssueCode.DNS_REBINDING


def test_same_bytes_at_distinct_urls_preserve_source_identity() -> None:
    body = make_pdf(title="Shared title")
    resolver = FakeResolver({"a.example": (PUBLIC_A,), "b.example": (PUBLIC_B,)})
    connector = FakeConnector([_pdf_response(body), _pdf_response(body)])
    acquirer = _acquirer(resolver, connector)
    first = acquirer.acquire_remote(
        RemoteDocumentSource("https://a.example/p.pdf"), DocumentLimits()
    )
    second = acquirer.acquire_remote(
        RemoteDocumentSource("https://b.example/p.pdf"), DocumentLimits()
    )
    try:
        assert first.provenance.document_sha256 == second.provenance.document_sha256
        assert first.provenance.source != second.provenance.source
    finally:
        first.close()
        second.close()
