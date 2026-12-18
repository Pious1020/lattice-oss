"""Bounded child-process PDF parsing and truthful no-OCR behavior."""

from __future__ import annotations

import importlib.metadata
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from .document_acquisition import CancellationToken
from .document_chunks import (
    DocumentChunkLimitError,
    chunk_pages,
    extraction_sha256,
    normalize_page_text,
    sha256_text,
)
from .document_contracts import (
    DOCUMENT_NORMALIZATION_VERSION,
    AcquisitionProvenance,
    DocumentIssue,
    DocumentIssueCode,
    DocumentLimits,
    DocumentOutcomeStatus,
    DocumentPage,
    DocumentStage,
    DocumentUsage,
    OCRMode,
    OCRRecord,
    OCRStatus,
    PageTextSource,
    ParsedDocument,
    ParserIdentity,
)


SUPPORTED_PYPDF_VERSION = "6.14.2"


@dataclass(frozen=True, slots=True)
class BoundedProcessRequest:
    """Runner obligations for a parser child; no shell or inherited secrets."""

    argv: tuple[str, ...]
    cwd: Path
    readable_paths: tuple[Path, ...]
    writable_paths: tuple[Path, ...]
    environment: tuple[tuple[str, str], ...]
    timeout_seconds: float
    cpu_seconds: int
    memory_bytes: int
    output_bytes: int
    open_files: int
    process_count: int
    network_allowed: Literal[False] = False
    kill_process_tree: Literal[True] = True

    def __post_init__(self) -> None:
        if not self.argv or not all(
            isinstance(item, str) and item and "\x00" not in item for item in self.argv
        ):
            raise ValueError("bounded process argv is invalid")
        if not Path(self.argv[0]).is_absolute():
            raise ValueError("bounded process executable must be absolute")
        if not self.cwd.is_absolute() or any(
            not path.is_absolute() for path in self.readable_paths
        ):
            raise ValueError("bounded process paths must be absolute")
        if any(not path.is_absolute() for path in self.writable_paths):
            raise ValueError("bounded process paths must be absolute")
        environment = dict(self.environment)
        if len(environment) != len(self.environment):
            raise ValueError("bounded process environment contains duplicate keys")
        allowed = {"LANG", "LC_ALL", "TZ", "PYTHONNOUSERSITE", "PYTHONDONTWRITEBYTECODE"}
        if not set(environment).issubset(allowed):
            raise ValueError("bounded process environment is not sanitized")
        for value in (
            self.timeout_seconds,
            self.cpu_seconds,
            self.memory_bytes,
            self.output_bytes,
            self.open_files,
            self.process_count,
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise ValueError("bounded process limit is invalid")


@dataclass(frozen=True, slots=True)
class BoundedProcessResult:
    returncode: int
    stdout: str
    stderr: str
    duration_ms: int
    backend: str
    timed_out: bool = False
    canceled: bool = False
    output_truncated: bool = False
    resource_limit: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.returncode, bool) or not isinstance(self.returncode, int):
            raise ValueError("bounded process returncode is invalid")
        if not isinstance(self.stdout, str) or not isinstance(self.stderr, str):
            raise ValueError("bounded process output must be decoded text")
        if (
            isinstance(self.duration_ms, bool)
            or not isinstance(self.duration_ms, int)
            or self.duration_ms < 0
        ):
            raise ValueError("bounded process duration is invalid")
        if not isinstance(self.backend, str) or not self.backend or len(self.backend) > 120:
            raise ValueError("bounded process backend is invalid")
        if self.resource_limit is not None and (
            not isinstance(self.resource_limit, str) or len(self.resource_limit) > 80
        ):
            raise ValueError("bounded process resource limit is invalid")


class BoundedProcessRunner(Protocol):
    """Injected host runner that enforces deadline, limits, and process-tree kill."""

    @property
    def operational(self) -> bool: ...

    @property
    def backend(self) -> str: ...

    def run(
        self,
        request: BoundedProcessRequest,
        *,
        cancel: CancellationToken | None,
        deadline: float | None,
    ) -> BoundedProcessResult: ...


@dataclass(frozen=True, slots=True)
class DocumentParseOutcome:
    status: DocumentOutcomeStatus
    document: ParsedDocument | None
    issues: tuple[DocumentIssue, ...]
    usage: DocumentUsage


def _issue(
    code: DocumentIssueCode,
    message: str,
    *,
    page_number: int | None = None,
    retryable: bool = False,
) -> DocumentIssue:
    stage = (
        DocumentStage.OCR
        if code in {DocumentIssueCode.OCR_UNAVAILABLE, DocumentIssueCode.OCR_FAILED}
        else DocumentStage.PARSE
    )
    return DocumentIssue(code, stage, message, retryable, page_number)


def _parser_version() -> str | None:
    try:
        return importlib.metadata.version("pypdf")
    except importlib.metadata.PackageNotFoundError:
        return None


_WORKER_ERROR_CODES = {
    "parser_unavailable": DocumentIssueCode.PARSER_UNAVAILABLE,
    "password_protected": DocumentIssueCode.PASSWORD_PROTECTED,
    "malformed": DocumentIssueCode.MALFORMED,
    "truncated": DocumentIssueCode.TRUNCATED,
    "page_limit": DocumentIssueCode.PAGE_LIMIT,
    "object_limit": DocumentIssueCode.OBJECT_LIMIT,
    "output_limit": DocumentIssueCode.OUTPUT_LIMIT,
    "parser_failed": DocumentIssueCode.PARSER_FAILED,
    "invalid_request": DocumentIssueCode.PARSER_FAILED,
}


_PUBLIC_ERROR_MESSAGES = {
    DocumentIssueCode.PARSER_UNAVAILABLE: "The configured local PDF parser is unavailable.",
    DocumentIssueCode.PASSWORD_PROTECTED: "The PDF requires a password and was not parsed.",
    DocumentIssueCode.MALFORMED: "The PDF is malformed and could not be parsed safely.",
    DocumentIssueCode.TRUNCATED: "The PDF is truncated and could not be parsed safely.",
    DocumentIssueCode.PAGE_LIMIT: "The PDF page count exceeded its configured bound.",
    DocumentIssueCode.OBJECT_LIMIT: "The PDF object count exceeded its configured bound.",
    DocumentIssueCode.OUTPUT_LIMIT: "The PDF extracted output exceeded its configured bound.",
    DocumentIssueCode.PARSER_FAILED: "The PDF parser failed safely.",
}


class PypdfDocumentParser:
    """Invoke pypdf 6.14.2 only through an injected bounded child runner."""

    def __init__(
        self,
        runner: BoundedProcessRunner,
        *,
        python_executable: str | Path | None = None,
        parser_version: str | None = None,
        optional_fallbacks: tuple[str, ...] = (),
        monotonic=time.monotonic,
    ) -> None:
        if not callable(getattr(runner, "run", None)):
            raise TypeError("a bounded process runner is required")
        executable = Path(python_executable or sys.executable)
        if not executable.is_absolute():
            raise ValueError("python_executable must be absolute")
        version = parser_version if parser_version is not None else _parser_version()
        if version is not None and (not isinstance(version, str) or len(version) > 80):
            raise ValueError("parser_version is invalid")
        if any(
            not isinstance(item, str) or not item or len(item) > 80 for item in optional_fallbacks
        ):
            raise ValueError("optional parser fallback identity is invalid")
        self._runner = runner
        self._python_executable = executable
        self._version = version
        self.optional_fallbacks = optional_fallbacks
        self._monotonic = monotonic

    @property
    def available(self) -> bool:
        return self.configured and self.runner_operational

    @property
    def configured(self) -> bool:
        return self._version == SUPPORTED_PYPDF_VERSION

    @property
    def runner_operational(self) -> bool:
        return getattr(self._runner, "operational", False) is True

    @property
    def runner_backend(self) -> str | None:
        backend = getattr(self._runner, "backend", None)
        return backend if isinstance(backend, str) and backend else None

    @property
    def identity(self) -> ParserIdentity | None:
        return ParserIdentity("pypdf", self._version) if self.configured else None

    def parse(
        self,
        path: Path,
        provenance: AcquisitionProvenance,
        limits: DocumentLimits,
        *,
        ocr_mode: OCRMode,
        cancel: CancellationToken | None = None,
        deadline: float | None = None,
    ) -> DocumentParseOutcome:
        if cancel is not None and cancel.is_cancelled():
            issue = _issue(DocumentIssueCode.CANCELED, "Document parsing was canceled.")
            return DocumentParseOutcome(
                DocumentOutcomeStatus.CANCELED, None, (issue,), DocumentUsage()
            )
        if deadline is not None and self._monotonic() >= deadline:
            issue = _issue(
                DocumentIssueCode.DEADLINE_EXCEEDED,
                "Document parsing exceeded its absolute deadline.",
                retryable=True,
            )
            return DocumentParseOutcome(
                DocumentOutcomeStatus.FAILED, None, (issue,), DocumentUsage()
            )
        if not self.available:
            message = (
                "pypdf 6.14.2 is required for local PDF parsing."
                if not self.configured
                else "The bounded PDF parser runner is not operational."
            )
            issue = _issue(
                DocumentIssueCode.PARSER_UNAVAILABLE,
                message,
            )
            return DocumentParseOutcome(
                DocumentOutcomeStatus.UNAVAILABLE,
                None,
                (issue,),
                DocumentUsage(),
            )
        path = path.resolve(strict=True)
        config = json.dumps(
            {
                "max_pages": limits.max_pages,
                "max_objects": limits.max_objects,
                "max_page_chars": limits.max_page_chars,
                "max_total_chars": limits.max_total_chars,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        request = BoundedProcessRequest(
            argv=(
                str(self._python_executable),
                "-m",
                "research_tools._pdf_worker",
                str(path),
                config,
            ),
            cwd=path.parent,
            readable_paths=(path.parent,),
            writable_paths=(),
            environment=(
                ("LANG", "C.UTF-8"),
                ("LC_ALL", "C.UTF-8"),
                ("PYTHONNOUSERSITE", "1"),
                ("PYTHONDONTWRITEBYTECODE", "1"),
            ),
            timeout_seconds=limits.parser_wall_seconds,
            cpu_seconds=limits.parser_cpu_seconds,
            memory_bytes=limits.parser_memory_bytes,
            output_bytes=limits.parser_output_bytes,
            open_files=limits.parser_open_files,
            process_count=limits.parser_process_count,
        )
        try:
            result = self._runner.run(request, cancel=cancel, deadline=deadline)
        except TimeoutError:
            issue = _issue(
                DocumentIssueCode.PARSER_TIMEOUT,
                "The PDF parser exceeded its bounded wall time.",
                retryable=True,
            )
            return DocumentParseOutcome(
                DocumentOutcomeStatus.FAILED,
                None,
                (issue,),
                DocumentUsage(parser_attempts=1),
            )
        except Exception:
            issue = _issue(DocumentIssueCode.PARSER_FAILED, "The PDF parser failed safely.")
            return DocumentParseOutcome(
                DocumentOutcomeStatus.FAILED,
                None,
                (issue,),
                DocumentUsage(parser_attempts=1),
            )
        if not isinstance(result, BoundedProcessResult):
            issue = _issue(DocumentIssueCode.PARSER_FAILED, "The PDF parser failed safely.")
            return DocumentParseOutcome(
                DocumentOutcomeStatus.FAILED,
                None,
                (issue,),
                DocumentUsage(parser_attempts=1),
            )
        usage = DocumentUsage(parser_attempts=1, parser_wall_ms=result.duration_ms)
        if result.canceled or (cancel is not None and cancel.is_cancelled()):
            issue = _issue(DocumentIssueCode.CANCELED, "Document parsing was canceled.")
            return DocumentParseOutcome(DocumentOutcomeStatus.CANCELED, None, (issue,), usage)
        if result.timed_out:
            issue = _issue(
                DocumentIssueCode.PARSER_TIMEOUT,
                "The PDF parser exceeded its bounded wall time.",
                retryable=True,
            )
            return DocumentParseOutcome(DocumentOutcomeStatus.FAILED, None, (issue,), usage)
        if result.output_truncated:
            issue = _issue(
                DocumentIssueCode.OUTPUT_LIMIT,
                "The PDF parser exceeded its bounded process output.",
            )
            return DocumentParseOutcome(DocumentOutcomeStatus.FAILED, None, (issue,), usage)
        if result.resource_limit is not None:
            issue = _issue(
                DocumentIssueCode.RESOURCE_LIMIT,
                "The PDF parser reached a CPU, memory, file, or process limit.",
            )
            return DocumentParseOutcome(DocumentOutcomeStatus.FAILED, None, (issue,), usage)
        if (
            result.returncode != 0
            or len(result.stdout.encode("utf-8")) > limits.parser_output_bytes
        ):
            issue = _issue(DocumentIssueCode.PARSER_FAILED, "The PDF parser failed safely.")
            return DocumentParseOutcome(DocumentOutcomeStatus.FAILED, None, (issue,), usage)
        try:
            payload = json.loads(result.stdout)
        except (json.JSONDecodeError, UnicodeError, RecursionError):
            issue = _issue(
                DocumentIssueCode.PARSER_FAILED, "The PDF parser returned invalid output."
            )
            return DocumentParseOutcome(DocumentOutcomeStatus.FAILED, None, (issue,), usage)
        if (
            not isinstance(payload, dict)
            or payload.get("schema_version") != 1
            or not isinstance(payload.get("ok"), bool)
        ):
            issue = _issue(
                DocumentIssueCode.PARSER_FAILED, "The PDF parser returned invalid output."
            )
            return DocumentParseOutcome(DocumentOutcomeStatus.FAILED, None, (issue,), usage)
        if payload["ok"] is False:
            return self._worker_failure(payload, usage)
        return self._parsed(payload, provenance, limits, ocr_mode, usage)

    @staticmethod
    def _worker_failure(payload: dict[str, object], usage: DocumentUsage) -> DocumentParseOutcome:
        error = payload.get("error")
        if not isinstance(error, dict) or set(error) != {"code", "message"}:
            code = DocumentIssueCode.PARSER_FAILED
        else:
            code = _WORKER_ERROR_CODES.get(error.get("code"), DocumentIssueCode.PARSER_FAILED)
        issue = _issue(code, _PUBLIC_ERROR_MESSAGES[code])
        status = (
            DocumentOutcomeStatus.UNAVAILABLE
            if code is DocumentIssueCode.PARSER_UNAVAILABLE
            else DocumentOutcomeStatus.FAILED
        )
        return DocumentParseOutcome(status, None, (issue,), usage)

    @staticmethod
    def _parsed(
        payload: dict[str, object],
        provenance: AcquisitionProvenance,
        limits: DocumentLimits,
        ocr_mode: OCRMode,
        process_usage: DocumentUsage,
    ) -> DocumentParseOutcome:
        try:
            expected = {
                "schema_version",
                "ok",
                "parser",
                "page_count",
                "object_count",
                "title",
                "security_flags",
                "pages",
            }
            if set(payload) != expected:
                raise ValueError
            parser_value = payload["parser"]
            if not isinstance(parser_value, dict) or set(parser_value) != {"name", "version"}:
                raise ValueError
            if parser_value != {"name": "pypdf", "version": SUPPORTED_PYPDF_VERSION}:
                raise ValueError
            parser = ParserIdentity("pypdf", SUPPORTED_PYPDF_VERSION)
            page_count = payload["page_count"]
            object_count = payload["object_count"]
            raw_pages = payload["pages"]
            if (
                isinstance(page_count, bool)
                or not isinstance(page_count, int)
                or not 1 <= page_count <= limits.max_pages
                or isinstance(object_count, bool)
                or not isinstance(object_count, int)
                or not 0 <= object_count <= limits.max_objects
                or not isinstance(raw_pages, list)
                or len(raw_pages) != page_count
            ):
                raise ValueError
            title = payload["title"]
            if title is not None and (
                not isinstance(title, str) or not title or len(title.encode("utf-8")) > 500
            ):
                raise ValueError
            raw_flags = payload["security_flags"]
            if (
                not isinstance(raw_flags, list)
                or len(raw_flags) > 16
                or not all(isinstance(item, str) and 0 < len(item) <= 80 for item in raw_flags)
            ):
                raise ValueError

            pages: list[DocumentPage] = []
            issues: list[DocumentIssue] = []
            total_chars = 0
            page_failures = 0
            for index, raw_page in enumerate(raw_pages, start=1):
                if not isinstance(raw_page, dict) or set(raw_page) != {
                    "page_number",
                    "text",
                    "image_count",
                    "error",
                    "security_flags",
                }:
                    raise ValueError
                if raw_page["page_number"] != index or not isinstance(raw_page["text"], str):
                    raise ValueError
                image_count = raw_page["image_count"]
                if (
                    isinstance(image_count, bool)
                    or not isinstance(image_count, int)
                    or not 0 <= image_count <= 10_000
                ):
                    raise ValueError
                raw_error = raw_page["error"]
                if raw_error not in {None, "page_parse_failed"}:
                    raise ValueError
                page_flags = raw_page["security_flags"]
                if not isinstance(page_flags, list) or not all(
                    isinstance(item, str) and 0 < len(item) <= 80 for item in page_flags
                ):
                    raise ValueError
                text = normalize_page_text(raw_page["text"])
                if len(text) > limits.max_page_chars:
                    raise ValueError
                total_chars += len(text)
                if total_chars > limits.max_total_chars:
                    raise ValueError
                page_issues: list[DocumentIssue] = []
                if raw_error is not None:
                    page_failures += 1
                    issue = _issue(
                        DocumentIssueCode.PAGE_PARSE_FAILED,
                        "One PDF page could not be parsed safely.",
                        page_number=index,
                    )
                    page_issues.append(issue)
                    issues.append(issue)
                if text:
                    source = PageTextSource.EMBEDDED
                    ocr = OCRRecord(OCRStatus.NOT_NEEDED)
                else:
                    source = PageTextSource.NONE
                    no_text = _issue(
                        DocumentIssueCode.NO_TEXT,
                        "The PDF page contains no extractable embedded text.",
                        page_number=index,
                    )
                    page_issues.append(no_text)
                    issues.append(no_text)
                    if ocr_mode is OCRMode.NEVER:
                        ocr = OCRRecord(OCRStatus.NOT_REQUESTED)
                    else:
                        unavailable = _issue(
                            DocumentIssueCode.OCR_UNAVAILABLE,
                            "Local OCR capability is unavailable for this PDF page.",
                            page_number=index,
                        )
                        page_issues.append(unavailable)
                        issues.append(unavailable)
                        ocr = OCRRecord(
                            OCRStatus.UNAVAILABLE,
                            limitations=("No local OCR backend is installed.",),
                        )
                pages.append(
                    DocumentPage(
                        page_number=index,
                        text=text,
                        text_sha256=sha256_text(text),
                        text_source=source,
                        ocr=ocr,
                        image_count=image_count,
                        issues=tuple(page_issues),
                    )
                )
            pages_tuple = tuple(pages)
            chunks = chunk_pages(
                pages_tuple,
                document_sha256=provenance.document_sha256,
                limits=limits,
            )
            extraction_digest = extraction_sha256(pages_tuple)
            document = ParsedDocument(
                provenance=provenance,
                extraction_sha256=extraction_digest,
                normalization_version=DOCUMENT_NORMALIZATION_VERSION,
                parser=parser,
                page_count=page_count,
                pages=pages_tuple,
                chunks=chunks,
                title=title,
                security_flags=tuple(sorted(set(raw_flags))),
                issues=tuple(issues),
            )
        except DocumentChunkLimitError:
            issue = DocumentIssue(
                DocumentIssueCode.OUTPUT_LIMIT,
                DocumentStage.CHUNK,
                "The deterministic document chunk count exceeded its configured bound.",
            )
            return DocumentParseOutcome(
                DocumentOutcomeStatus.FAILED,
                None,
                (issue,),
                process_usage,
            )
        except (TypeError, ValueError, UnicodeError, RecursionError):
            issue = _issue(
                DocumentIssueCode.PARSER_FAILED, "The PDF parser returned invalid output."
            )
            return DocumentParseOutcome(
                DocumentOutcomeStatus.FAILED,
                None,
                (issue,),
                process_usage,
            )

        pages_with_text = sum(bool(page.text) for page in pages_tuple)
        pages_without_text = page_count - pages_with_text
        parse_usage = DocumentUsage(
            pages_attempted=page_count,
            pages_parsed=page_count - page_failures,
            pages_with_text=pages_with_text,
            pages_without_text=pages_without_text,
            extracted_chars=total_chars,
            chunk_count=len(chunks),
        )
        usage = process_usage.merged(parse_usage)
        if pages_without_text == 0 and page_failures == 0:
            status = DocumentOutcomeStatus.COMPLETE
        elif pages_with_text > 0:
            status = DocumentOutcomeStatus.PARTIAL
        elif ocr_mode is OCRMode.REQUIRED:
            status = DocumentOutcomeStatus.UNAVAILABLE
        elif ocr_mode is OCRMode.NEVER:
            status = DocumentOutcomeStatus.FAILED
        else:
            status = DocumentOutcomeStatus.UNAVAILABLE
        return DocumentParseOutcome(status, document, tuple(issues), usage)


__all__ = [
    "BoundedProcessRequest",
    "BoundedProcessResult",
    "BoundedProcessRunner",
    "DocumentParseOutcome",
    "PypdfDocumentParser",
    "SUPPORTED_PYPDF_VERSION",
]
