"""Attested, bounded acquisition for public HTTPS PDFs and owned attachments."""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import os
import queue
import re
import socket
import ssl
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path, PurePosixPath
from typing import Any, Protocol
from urllib.parse import SplitResult, urljoin, urlsplit, urlunsplit

from .document_contracts import (
    AcquisitionProvenance,
    DocumentIssue,
    DocumentIssueCode,
    DocumentLimits,
    DocumentSourceIdentity,
    DocumentSourceKind,
    DocumentStage,
    DocumentUsage,
    LocalAttachmentSource,
    MimeEvidence,
    RedirectHop,
    RemoteDocumentSource,
)


_PDF_MAGIC = re.compile(rb"%PDF-[12]\.[0-9]")
_HTML_PREFIX = re.compile(rb"\s*(?:<!doctype\s+html|<html\b|<head\b|<body\b)", re.I)
_CONTENT_LENGTH = re.compile(r"[0-9]{1,10}\Z", re.ASCII)
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_PDF_MEDIA_TYPES = frozenset({"application/pdf", "application/x-pdf"})
_NEUTRAL_MEDIA_TYPES = frozenset({"application/octet-stream", "binary/octet-stream"})
_METADATA_HOSTS = frozenset(
    {
        "instance-data",
        "instance-data.ec2.internal",
        "metadata.google.internal",
        "metadata.goog",
    }
)
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


class CancellationToken(Protocol):
    def is_cancelled(self) -> bool: ...


class Resolver(Protocol):
    def __call__(self, host: str, port: int, timeout_seconds: float) -> Sequence[str]: ...


class HTTPSResponse(Protocol):
    status: int
    headers: Any

    def read(self, amount: int = -1) -> bytes: ...


class HTTPSConnection(Protocol):
    @property
    def connected_ip(self) -> str: ...

    def request(self, method: str, target: str, *, headers: Mapping[str, str]) -> None: ...

    def getresponse(self) -> HTTPSResponse: ...

    def set_read_timeout(self, timeout_seconds: float) -> None: ...

    def close(self) -> None: ...


class HTTPSConnector(Protocol):
    def __call__(
        self,
        host: str,
        address: str,
        timeout_seconds: float,
    ) -> HTTPSConnection: ...


@dataclass(frozen=True, slots=True)
class _ParsedURL:
    canonical: str
    host: str
    target: str
    literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None


class DocumentAcquisitionFailure(RuntimeError):
    """Typed, bounded failure crossing the document-service seam."""

    def __init__(self, issue: DocumentIssue, *, usage: DocumentUsage | None = None) -> None:
        super().__init__(issue.message)
        self.issue = issue
        self.usage = usage or DocumentUsage()


@dataclass(slots=True)
class AcquiredDocumentHandle:
    """Private staged bytes plus public provenance; always explicitly closed."""

    path: Path
    stage_dir: Path
    provenance: AcquisitionProvenance
    usage: DocumentUsage
    _closed: bool = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.path.unlink(missing_ok=True)
        finally:
            try:
                self.stage_dir.rmdir()
            except FileNotFoundError:
                pass

    def __enter__(self) -> AcquiredDocumentHandle:
        return self

    def __exit__(self, _type, _value, _traceback) -> None:
        self.close()


def _issue(
    code: DocumentIssueCode,
    stage: DocumentStage,
    message: str,
    *,
    retryable: bool = False,
) -> DocumentAcquisitionFailure:
    return DocumentAcquisitionFailure(DocumentIssue(code, stage, message, retryable))


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _is_cancelled(cancel: CancellationToken | None) -> bool:
    return cancel is not None and cancel.is_cancelled()


def _check_cancel(cancel: CancellationToken | None) -> None:
    if _is_cancelled(cancel):
        raise _issue(
            DocumentIssueCode.CANCELED,
            DocumentStage.ADMISSION,
            "Document operation was canceled.",
        )


def _remaining(now: Callable[[], float], deadline: float) -> float:
    value = deadline - now()
    if value <= 0:
        raise _issue(
            DocumentIssueCode.DEADLINE_EXCEEDED,
            DocumentStage.DOWNLOAD,
            "Document operation exceeded its absolute deadline.",
            retryable=True,
        )
    return value


def _normalise_host(host: str) -> str:
    try:
        value = host.rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError("host is invalid") from exc
    if (
        not value
        or len(value) > 253
        or any(not _HOST_LABEL.fullmatch(part) for part in value.split("."))
    ):
        raise ValueError("host is invalid")
    if (
        value in _METADATA_HOSTS
        or value == "localhost"
        or value.endswith(".localhost")
        or value.endswith(".local")
        or value.endswith(".internal")
    ):
        raise ValueError("host is not public")
    return value


def _is_public_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
        or not address.is_global
    ):
        return False
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None and not _is_public_address(address.ipv4_mapped):
            return False
        if address.sixtofour is not None and not _is_public_address(address.sixtofour):
            return False
        if address.teredo is not None:
            server, client = address.teredo
            if not _is_public_address(server) or not _is_public_address(client):
                return False
    return True


def _parse_public_https(value: str) -> _ParsedURL:
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > 2_048:
        raise ValueError("URL is missing or too long")
    try:
        parsed: SplitResult = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("URL is malformed") from exc
    if (
        parsed.scheme.lower() != "https"
        or parsed.hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
        or "\\" in value
        or any(character.isspace() or ord(character) < 32 for character in value)
    ):
        raise ValueError("URL is not an unambiguous public HTTPS URL")
    try:
        literal = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        host = _normalise_host(parsed.hostname)
        literal = None
        netloc = host
    else:
        if not _is_public_address(literal):
            raise ValueError("URL address is not public")
        host = literal.compressed
        netloc = f"[{host}]" if isinstance(literal, ipaddress.IPv6Address) else host
    path = parsed.path or "/"
    canonical = urlunsplit(("https", netloc, path, parsed.query, ""))
    target = urlunsplit(("", "", path, parsed.query, ""))
    return _ParsedURL(canonical, host, target, literal)


class SystemResolver:
    """Bound blocking getaddrinfo with a daemon thread and caller deadline."""

    def __call__(self, host: str, port: int, timeout_seconds: float) -> tuple[str, ...]:
        results: queue.Queue[tuple[bool, object]] = queue.Queue(maxsize=1)

        def resolve() -> None:
            try:
                records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                addresses = tuple(sorted({record[4][0] for record in records}))
                results.put_nowait((True, addresses))
            except Exception as exc:  # pragma: no cover - platform resolver errors vary
                results.put_nowait((False, exc))

        threading.Thread(target=resolve, name="lattice-document-dns", daemon=True).start()
        try:
            succeeded, value = results.get(timeout=timeout_seconds)
        except queue.Empty as exc:
            raise TimeoutError("DNS resolution timed out") from exc
        if not succeeded:
            assert isinstance(value, Exception)
            raise value
        assert isinstance(value, tuple)
        return value


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, address: str, timeout_seconds: float) -> None:
        super().__init__(
            host=host,
            port=443,
            timeout=timeout_seconds,
            context=ssl.create_default_context(),
        )
        self._address = address
        self._connected_ip: str | None = None

    def connect(self) -> None:
        raw = socket.create_connection((self._address, 443), self.timeout)
        try:
            peer = ipaddress.ip_address(raw.getpeername()[0]).compressed
            wrapped = self._context.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise
        self._connected_ip = peer
        self.sock = wrapped

    @property
    def connected_ip(self) -> str:
        if self._connected_ip is None:
            raise RuntimeError("HTTPS connection has not connected")
        return self._connected_ip

    def set_read_timeout(self, timeout_seconds: float) -> None:
        if self.sock is None:
            raise RuntimeError("HTTPS connection has not connected")
        self.sock.settimeout(timeout_seconds)


def default_https_connector(
    host: str,
    address: str,
    timeout_seconds: float,
) -> HTTPSConnection:
    connection = _PinnedHTTPSConnection(host, address, timeout_seconds)
    connection.connect()
    return connection


def _header_values(headers: Any, name: str) -> tuple[str, ...]:
    getter = getattr(headers, "get_all", None)
    if callable(getter):
        values = getter(name, [])
        return tuple(item for item in values if isinstance(item, str))
    if isinstance(headers, Mapping):
        value = headers.get(name) or headers.get(name.lower())
        if value is None:
            return ()
        if isinstance(value, str):
            return (value,)
        if isinstance(value, Sequence):
            return tuple(item for item in value if isinstance(item, str))
    return ()


def _single_header(headers: Any, name: str, *, required: bool = False) -> str | None:
    values = _header_values(headers, name)
    if not values:
        if required:
            raise ValueError(f"{name} is required")
        return None
    if len(values) != 1 or not values[0].strip() or len(values[0].encode("utf-8")) > 2_048:
        raise ValueError(f"{name} is ambiguous")
    return values[0].strip()


def _content_disposition_filename(value: str | None) -> str | None:
    if value is None:
        return None
    message = Message()
    message["content-disposition"] = value
    filename = message.get_filename()
    if not isinstance(filename, str):
        return None
    leaf = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not leaf or len(leaf.encode("utf-8")) > 255 or any(ord(char) < 32 for char in leaf):
        return None
    return leaf


def _normalised_media_type(value: str | None) -> str | None:
    if value is None:
        return None
    media_type = value.split(";", 1)[0].strip().casefold()
    if not media_type or len(media_type) > 120:
        raise ValueError("content type is malformed")
    return media_type


def _mime_evidence(
    prefix: bytes,
    *,
    declared: str | None,
    final_url: str,
    disposition: str | None,
) -> MimeEvidence:
    match = _PDF_MAGIC.search(prefix[:1_024])
    magic_offset = match.start() if match is not None else None
    parsed = urlsplit(final_url)
    url_suffix = PurePosixPath(parsed.path).suffix.casefold() or None
    filename = _content_disposition_filename(disposition)
    disposition_suffix = Path(filename).suffix.casefold() if filename else None
    if magic_offset is None:
        if _HTML_PREFIX.search(prefix[:4_096]):
            raise _issue(
                DocumentIssueCode.HTML_LANDING_PAGE,
                DocumentStage.MIME,
                "The requested document resolved to an HTML landing page, not PDF bytes.",
            )
        raise _issue(
            DocumentIssueCode.NOT_PDF,
            DocumentStage.MIME,
            "The acquired bytes do not contain a bounded PDF signature.",
        )
    warnings: list[str] = []
    if declared is not None and declared not in _PDF_MEDIA_TYPES | _NEUTRAL_MEDIA_TYPES:
        raise _issue(
            DocumentIssueCode.MIME_MISMATCH,
            DocumentStage.MIME,
            "The declared media type contradicts the PDF byte signature.",
        )
    if declared not in _PDF_MEDIA_TYPES:
        warnings.append("PDF admitted by magic with a missing or generic binary media type.")
    if url_suffix not in {None, ".pdf"}:
        warnings.append("The final URL suffix does not identify a PDF.")
    if disposition_suffix not in {None, ".pdf"}:
        warnings.append("The response filename suffix does not identify a PDF.")
    decision = "pdf_magic_and_mime" if declared in _PDF_MEDIA_TYPES else "pdf_magic_binary"
    return MimeEvidence(
        declared,
        url_suffix,
        filename,
        disposition_suffix,
        magic_offset,
        decision,
        tuple(warnings),
    )


def _resolved_hash(addresses: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(addresses).encode("ascii")).hexdigest()


def _create_stage() -> tuple[Path, Path]:
    try:
        directory = Path(tempfile.mkdtemp(prefix="lattice-research-document-")).resolve()
        path = directory / "document.pdf"
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
        return directory, path
    except OSError:
        raise _issue(
            DocumentIssueCode.TEMPORARY_STORAGE_FAILURE,
            DocumentStage.ADMISSION,
            "Private temporary document storage is unavailable.",
        ) from None


class SafeDocumentAcquirer:
    """Acquire exact PDF bytes without trusting search or provider MIME hints."""

    def __init__(
        self,
        *,
        resolver: Resolver | None = None,
        connector: HTTPSConnector = default_https_connector,
        clock: Callable[[], datetime] = _utc_now,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._resolver = resolver or SystemResolver()
        self._connector = connector
        self._clock = clock
        self._monotonic = monotonic
        if not callable(self._resolver) or not callable(connector):
            raise TypeError("resolver and connector must be callable")

    @property
    def remote_available(self) -> bool:
        return True

    def stage_local(
        self,
        source: LocalAttachmentSource,
        limits: DocumentLimits,
        *,
        cancel: CancellationToken | None = None,
        deadline: float | None = None,
    ) -> AcquiredDocumentHandle:
        _check_cancel(cancel)
        if deadline is not None:
            if isinstance(deadline, bool) or not isinstance(deadline, (int, float)):
                raise _issue(
                    DocumentIssueCode.INVALID_REQUEST,
                    DocumentStage.ADMISSION,
                    "Document deadline must be an absolute monotonic timestamp.",
                )
            _remaining(self._monotonic, float(deadline))
        if not source.content or len(source.content) > limits.max_download_bytes:
            raise _issue(
                DocumentIssueCode.TOO_LARGE,
                DocumentStage.ADMISSION,
                "Local attachment bytes are empty or exceed the document limit.",
            )
        digest_state = hashlib.sha256()
        for offset in range(0, len(source.content), 64 * 1024):
            _check_cancel(cancel)
            if deadline is not None:
                _remaining(self._monotonic, float(deadline))
            digest_state.update(source.content[offset : offset + 64 * 1024])
        digest = digest_state.hexdigest()
        if digest != source.expected_sha256:
            raise _issue(
                DocumentIssueCode.ATTACHMENT_HASH_MISMATCH,
                DocumentStage.ADMISSION,
                "Local attachment bytes do not match their ownership-bound hash.",
            )
        declared = _normalised_media_type(source.media_type)
        mime = _mime_evidence(
            source.content[:8_192],
            declared=declared,
            final_url=f"https://attachment.invalid/{source.display_name}",
            disposition=f'attachment; filename="{source.display_name}"',
        )
        stage_dir, path = _create_stage()
        try:
            with path.open("wb") as output:
                for offset in range(0, len(source.content), 64 * 1024):
                    _check_cancel(cancel)
                    if deadline is not None:
                        _remaining(self._monotonic, float(deadline))
                    output.write(source.content[offset : offset + 64 * 1024])
            path.chmod(0o600)
            provenance = AcquisitionProvenance(
                DocumentSourceIdentity(
                    kind=DocumentSourceKind.LOCAL_ATTACHMENT,
                    attachment_id=source.attachment_id,
                    display_name=source.display_name,
                ),
                digest,
                len(source.content),
                "application/pdf",
                None,
                mime,
            )
            return AcquiredDocumentHandle(
                path,
                stage_dir,
                provenance,
                DocumentUsage(fetched_bytes=len(source.content)),
            )
        except Exception:
            path.unlink(missing_ok=True)
            stage_dir.rmdir()
            raise

    def acquire_remote(
        self,
        source: RemoteDocumentSource,
        limits: DocumentLimits,
        *,
        cancel: CancellationToken | None = None,
        deadline: float | None = None,
    ) -> AcquiredDocumentHandle:
        _check_cancel(cancel)
        try:
            current = _parse_public_https(source.url)
        except ValueError:
            raise _issue(
                DocumentIssueCode.UNSAFE_URL,
                DocumentStage.ADMISSION,
                "Document source is not a permitted public HTTPS URL.",
            ) from None
        landing: str | None = None
        if source.landing_url is not None:
            try:
                landing = _parse_public_https(source.landing_url).canonical
            except ValueError:
                # Discovery metadata is never fetch authority and cannot veto a safe candidate.
                landing = None
        started = self._monotonic()
        effective_deadline = started + limits.total_timeout_seconds
        if deadline is not None:
            if isinstance(deadline, bool) or not isinstance(deadline, (int, float)):
                raise _issue(
                    DocumentIssueCode.INVALID_REQUEST,
                    DocumentStage.ADMISSION,
                    "Document deadline must be an absolute monotonic timestamp.",
                )
            effective_deadline = min(effective_deadline, float(deadline))

        requested = current.canonical
        visited = {requested}
        hops: list[RedirectHop] = []
        fetched_bytes = 0
        stage_dir: Path | None = None
        path: Path | None = None
        try:
            while True:
                _check_cancel(cancel)
                addresses = self._resolve(current, limits, effective_deadline)
                connection = self._connect(
                    current,
                    addresses,
                    limits,
                    effective_deadline,
                )
                try:
                    _check_cancel(cancel)
                    read_timeout = min(
                        limits.read_timeout_seconds,
                        _remaining(self._monotonic, effective_deadline),
                    )
                    connection.set_read_timeout(read_timeout)
                    connection.request(
                        "GET",
                        current.target,
                        headers={
                            "Host": (
                                f"[{current.host}]"
                                if isinstance(current.literal, ipaddress.IPv6Address)
                                else current.host
                            ),
                            "Accept": "application/pdf,application/octet-stream;q=0.8",
                            "Accept-Encoding": "identity",
                            "Cache-Control": "no-cache",
                            "Connection": "close",
                            "User-Agent": "Lattice-Research-Document/1",
                        },
                    )
                    response = connection.getresponse()
                    peer = self._validated_peer(connection.connected_ip, addresses)
                    hops.append(RedirectHop(current.canonical, peer, _resolved_hash(addresses)))
                    post_addresses = self._resolve(current, limits, effective_deadline)
                    if tuple(post_addresses) != tuple(addresses):
                        raise _issue(
                            DocumentIssueCode.DNS_REBINDING,
                            DocumentStage.DNS,
                            "Document destination changed during the attested request.",
                        )

                    if response.status in _REDIRECT_STATUSES:
                        try:
                            raw_location = _single_header(
                                response.headers, "Location", required=True
                            )
                            assert raw_location is not None
                            target = _parse_public_https(urljoin(current.canonical, raw_location))
                        except (AssertionError, ValueError):
                            raise _issue(
                                DocumentIssueCode.INVALID_REDIRECT,
                                DocumentStage.REDIRECT,
                                "Document redirect target is missing, ambiguous, or unsafe.",
                            ) from None
                        if len(hops) - 1 >= limits.max_redirects:
                            raise _issue(
                                DocumentIssueCode.REDIRECT_LIMIT,
                                DocumentStage.REDIRECT,
                                "Document redirect limit was exceeded.",
                            )
                        if target.canonical in visited:
                            raise _issue(
                                DocumentIssueCode.REDIRECT_LOOP,
                                DocumentStage.REDIRECT,
                                "Document redirect loop was rejected.",
                            )
                        visited.add(target.canonical)
                        current = target
                        continue
                    if response.status != 200:
                        raise _issue(
                            DocumentIssueCode.HTTP_STATUS,
                            DocumentStage.DOWNLOAD,
                            "Document server returned an unavailable HTTP status.",
                            retryable=response.status >= 500 or response.status == 429,
                        )

                    try:
                        content_encoding = _single_header(response.headers, "Content-Encoding")
                        if (
                            content_encoding is not None
                            and content_encoding.casefold() != "identity"
                        ):
                            raise _issue(
                                DocumentIssueCode.UNSUPPORTED_CONTENT_ENCODING,
                                DocumentStage.DOWNLOAD,
                                "Encoded document responses are unsupported for exact byte hashing.",
                            )
                        content_length: int | None = None
                        raw_length = _single_header(response.headers, "Content-Length")
                        if raw_length is not None:
                            if _CONTENT_LENGTH.fullmatch(raw_length) is None:
                                raise ValueError("Content-Length is not bounded ASCII decimal")
                            content_length = int(raw_length)
                            if content_length < 1 or content_length > limits.max_download_bytes:
                                raise _issue(
                                    DocumentIssueCode.TOO_LARGE,
                                    DocumentStage.DOWNLOAD,
                                    "Document Content-Length is outside the byte bound.",
                                )
                        declared = _normalised_media_type(
                            _single_header(response.headers, "Content-Type")
                        )
                        disposition = _single_header(response.headers, "Content-Disposition")
                    except DocumentAcquisitionFailure:
                        raise
                    except (TypeError, ValueError):
                        raise _issue(
                            DocumentIssueCode.MIME_MISMATCH,
                            DocumentStage.MIME,
                            "Document response headers are malformed or ambiguous.",
                        ) from None

                    stage_dir, path = _create_stage()
                    digest = hashlib.sha256()
                    prefix = bytearray()
                    body_bytes = 0
                    with path.open("wb") as output:
                        while True:
                            _check_cancel(cancel)
                            read_timeout = min(
                                limits.read_timeout_seconds,
                                _remaining(self._monotonic, effective_deadline),
                            )
                            connection.set_read_timeout(read_timeout)
                            try:
                                chunk = response.read(64 * 1024)
                            except (TimeoutError, socket.timeout):
                                raise _issue(
                                    DocumentIssueCode.READ_TIMEOUT,
                                    DocumentStage.DOWNLOAD,
                                    "Document response exceeded its bounded read timeout.",
                                    retryable=True,
                                ) from None
                            if not isinstance(chunk, bytes):
                                raise _issue(
                                    DocumentIssueCode.MIME_MISMATCH,
                                    DocumentStage.DOWNLOAD,
                                    "Document transport returned a non-byte body.",
                                )
                            if not chunk:
                                break
                            fetched_bytes += len(chunk)
                            body_bytes += len(chunk)
                            if fetched_bytes > limits.max_download_bytes:
                                raise _issue(
                                    DocumentIssueCode.TOO_LARGE,
                                    DocumentStage.DOWNLOAD,
                                    "Document body exceeded its streaming byte bound.",
                                )
                            if len(prefix) < 8_192:
                                prefix.extend(chunk[: 8_192 - len(prefix)])
                            if len(prefix) >= 1_024 and _PDF_MAGIC.search(prefix[:1_024]) is None:
                                _mime_evidence(
                                    bytes(prefix),
                                    declared=declared,
                                    final_url=current.canonical,
                                    disposition=disposition,
                                )
                            digest.update(chunk)
                            output.write(chunk)
                    if content_length is not None and body_bytes != content_length:
                        code = (
                            DocumentIssueCode.TRUNCATED
                            if body_bytes < content_length
                            else DocumentIssueCode.MIME_MISMATCH
                        )
                        raise _issue(
                            code,
                            DocumentStage.DOWNLOAD,
                            "Document body length did not match its declared Content-Length.",
                        )
                    if fetched_bytes < 1:
                        raise _issue(
                            DocumentIssueCode.NOT_PDF,
                            DocumentStage.DOWNLOAD,
                            "Document response body was empty.",
                        )
                    mime = _mime_evidence(
                        bytes(prefix),
                        declared=declared,
                        final_url=current.canonical,
                        disposition=disposition,
                    )
                    final_addresses = self._resolve(current, limits, effective_deadline)
                    if tuple(final_addresses) != tuple(addresses):
                        raise _issue(
                            DocumentIssueCode.DNS_REBINDING,
                            DocumentStage.DNS,
                            "Document destination changed while the response body was read.",
                        )
                    path.chmod(0o600)
                    retrieval = self._clock()
                    if not isinstance(retrieval, datetime) or retrieval.tzinfo is None:
                        raise RuntimeError("document clock must return an aware datetime")
                    provenance = AcquisitionProvenance(
                        DocumentSourceIdentity(
                            kind=DocumentSourceKind.REMOTE,
                            requested_url=requested,
                            final_url=current.canonical,
                            landing_url=landing,
                            discovery_result_id=source.discovery_result_id,
                            display_name=source.title_hint,
                        ),
                        digest.hexdigest(),
                        fetched_bytes,
                        "application/pdf",
                        retrieval.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                        mime,
                        tuple(hops),
                    )
                    return AcquiredDocumentHandle(
                        path,
                        stage_dir,
                        provenance,
                        DocumentUsage(
                            fetched_bytes=fetched_bytes,
                            redirect_count=max(0, len(hops) - 1),
                        ),
                    )
                finally:
                    connection.close()
        except DocumentAcquisitionFailure as exc:
            if exc.usage == DocumentUsage():
                exc.usage = DocumentUsage(
                    fetched_bytes=fetched_bytes,
                    redirect_count=max(0, len(hops) - 1),
                )
            if path is not None:
                path.unlink(missing_ok=True)
            if stage_dir is not None:
                try:
                    stage_dir.rmdir()
                except FileNotFoundError:
                    pass
            raise
        except Exception:
            if path is not None:
                path.unlink(missing_ok=True)
            if stage_dir is not None:
                try:
                    stage_dir.rmdir()
                except FileNotFoundError:
                    pass
            raise _issue(
                DocumentIssueCode.TLS_FAILURE,
                DocumentStage.CONNECT,
                "Document transport failed before a safe result was available.",
                retryable=True,
            ) from None

    def _resolve(
        self,
        parsed: _ParsedURL,
        limits: DocumentLimits,
        deadline: float,
    ) -> tuple[str, ...]:
        if parsed.literal is not None:
            return (parsed.literal.compressed,)
        timeout = min(limits.connect_timeout_seconds, _remaining(self._monotonic, deadline))
        try:
            raw_addresses = self._resolver(parsed.host, 443, timeout)
            if (
                isinstance(raw_addresses, (str, bytes))
                or not isinstance(raw_addresses, Sequence)
                or not 1 <= len(raw_addresses) <= limits.max_dns_addresses
            ):
                raise ValueError
            addresses: set[str] = set()
            for raw_address in raw_addresses:
                if not isinstance(raw_address, str):
                    raise ValueError
                address = ipaddress.ip_address(raw_address)
                if not _is_public_address(address):
                    raise ValueError
                addresses.add(address.compressed)
            return tuple(sorted(addresses))
        except TimeoutError:
            raise _issue(
                DocumentIssueCode.CONNECT_TIMEOUT,
                DocumentStage.DNS,
                "Document DNS resolution exceeded its timeout.",
                retryable=True,
            ) from None
        except DocumentAcquisitionFailure:
            raise
        except Exception:
            raise _issue(
                DocumentIssueCode.DNS_FAILURE,
                DocumentStage.DNS,
                "Document destination could not be proven public.",
                retryable=True,
            ) from None

    def _connect(
        self,
        parsed: _ParsedURL,
        addresses: tuple[str, ...],
        limits: DocumentLimits,
        deadline: float,
    ) -> HTTPSConnection:
        last_error: Exception | None = None
        for address in addresses:
            timeout = min(limits.connect_timeout_seconds, _remaining(self._monotonic, deadline))
            connection: HTTPSConnection | None = None
            try:
                connection = self._connector(parsed.host, address, timeout)
                self._validated_peer(connection.connected_ip, (address,))
                return connection
            except DocumentAcquisitionFailure:
                if connection is not None:
                    try:
                        connection.close()
                    except (OSError, RuntimeError):
                        pass
                raise
            except (TimeoutError, socket.timeout) as exc:
                last_error = exc
            except (OSError, RuntimeError, ssl.SSLError) as exc:
                last_error = exc
        if isinstance(last_error, (TimeoutError, socket.timeout)):
            raise _issue(
                DocumentIssueCode.CONNECT_TIMEOUT,
                DocumentStage.CONNECT,
                "Document TLS connection exceeded its timeout.",
                retryable=True,
            )
        raise _issue(
            DocumentIssueCode.TLS_FAILURE,
            DocumentStage.CONNECT,
            "Document TLS connection failed safely.",
            retryable=True,
        )

    @staticmethod
    def _validated_peer(value: str, addresses: tuple[str, ...]) -> str:
        try:
            peer = ipaddress.ip_address(value)
        except (TypeError, ValueError):
            raise _issue(
                DocumentIssueCode.DNS_REBINDING,
                DocumentStage.CONNECT,
                "Document transport did not attest a valid connected peer.",
            ) from None
        if not _is_public_address(peer) or peer.compressed not in addresses:
            raise _issue(
                DocumentIssueCode.DNS_REBINDING,
                DocumentStage.CONNECT,
                "Document transport connected outside the validated address set.",
            )
        return peer.compressed


__all__ = [
    "AcquiredDocumentHandle",
    "CancellationToken",
    "DocumentAcquisitionFailure",
    "HTTPSConnection",
    "HTTPSConnector",
    "HTTPSResponse",
    "Resolver",
    "SafeDocumentAcquirer",
    "SystemResolver",
    "default_https_connector",
]
