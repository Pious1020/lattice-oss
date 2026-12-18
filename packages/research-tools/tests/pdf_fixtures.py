"""Deterministic, in-memory PDF fixtures for the bounded document lane."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from collections.abc import Mapping
from io import BytesIO
from types import MethodType

from research_tools.document_parser import BoundedProcessRequest, BoundedProcessResult


def _pdf_literal(value: str) -> bytes:
    escaped = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return escaped.encode("cp1252")


def _pdf_text_operand(value: str) -> bytes:
    try:
        return b"(" + _pdf_literal(value) + b")"
    except UnicodeEncodeError:
        encoded = b"\xfe\xff" + value.encode("utf-16-be")
        return b"<" + encoded.hex().upper().encode("ascii") + b">"


def make_pdf(
    pages: tuple[str | None, ...] = ("Lattice PDF fixture",),
    *,
    title: str = "Lattice Fixture",
    image_pages: frozenset[int] = frozenset(),
    active_content: bool = False,
    column_pages: Mapping[int, tuple[str, str]] | None = None,
) -> bytes:
    """Build a stable classic-xref PDF using only bounded ASCII fixture text."""

    if not pages:
        raise ValueError("fixture requires at least one page")
    objects: dict[int, bytes] = {}
    next_id = 3

    def add(value: bytes) -> int:
        nonlocal next_id
        object_id = next_id
        objects[object_id] = value
        next_id += 1
        return object_id

    font_id = add(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    column_pages = dict(column_pages or {})
    kids: list[int] = []
    for page_number, text in enumerate(pages, start=1):
        commands: list[bytes] = []
        if page_number in column_pages:
            for column, x in zip(column_pages[page_number], (72, 320), strict=True):
                for line_number, line in enumerate(column.split("\n")):
                    y = 720 - line_number * 18
                    commands.append(
                        b"BT /F1 12 Tf 1 0 0 1 "
                        + str(x).encode("ascii")
                        + b" "
                        + str(y).encode("ascii")
                        + b" Tm "
                        + _pdf_text_operand(line)
                        + b" Tj ET"
                    )
        elif text is not None:
            for line_number, line in enumerate(text.split("\n")):
                y = 720 - line_number * 18
                commands.append(
                    b"BT /F1 12 Tf 1 0 0 1 72 "
                    + str(y).encode("ascii")
                    + b" Tm "
                    + _pdf_text_operand(line)
                    + b" Tj ET"
                )
        resources = f"/Font << /F1 {font_id} 0 R >>".encode("ascii")
        if page_number in image_pages:
            image = (
                b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 "
                b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Length 1 >>\n"
                b"stream\n\x7f\nendstream"
            )
            image_id = add(image)
            resources += f" /XObject << /Im1 {image_id} 0 R >>".encode("ascii")
            commands.append(b"q 1 0 0 1 72 680 cm /Im1 Do Q")
        stream = b"\n".join(commands)
        content_id = add(
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream"
        )
        page_id = add(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            + b"/Resources << "
            + resources
            + b" >> "
            + f"/Contents {content_id} 0 R >>".encode("ascii")
        )
        kids.append(page_id)

    info_id = add(b"<< /Title (" + _pdf_literal(title) + b") >>")
    action = b" /OpenAction << /S /JavaScript /JS (fixture-only) >>" if active_content else b""
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R" + action + b" >>"
    kid_refs = b" ".join(f"{item} 0 R".encode("ascii") for item in kids)
    objects[2] = b"<< /Type /Pages /Kids [" + kid_refs + f"] /Count {len(kids)} >>".encode("ascii")

    header = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"
    body = bytearray(header)
    offsets = [0]
    for object_id in range(1, next_id):
        offsets.append(len(body))
        body.extend(f"{object_id} 0 obj\n".encode("ascii"))
        body.extend(objects[object_id])
        body.extend(b"\nendobj\n")
    xref_offset = len(body)
    body.extend(f"xref\n0 {next_id}\n".encode("ascii"))
    body.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        body.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    body.extend(
        b"trailer\n"
        + f"<< /Size {next_id} /Root 1 0 R /Info {info_id} 0 R >>\n".encode("ascii")
        + b"startxref\n"
        + str(xref_offset).encode("ascii")
        + b"\n%%EOF\n"
    )
    return bytes(body)


def make_password_pdf(password: str = "secret") -> bytes:
    """Build a deterministic RC4-40 encrypted blank PDF."""

    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, ByteStringObject

    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)

    def fixed_identifiers(instance: PdfWriter) -> None:
        fixed = ByteStringObject(b"lattice-pdf-fixture-id")
        instance._ID = ArrayObject([fixed, fixed])  # noqa: SLF001 - deterministic fixture seam

    writer.generate_file_identifiers = MethodType(fixed_identifiers, writer)
    writer.encrypt(password, algorithm="RC4-40")
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


class TrustedFixtureRunner:
    """Run only this module's generated fixtures in a fresh process for integration tests."""

    operational = True
    backend = "trusted-fixture-subprocess"

    def __init__(self, events: list[str] | None = None) -> None:
        self.requests: list[BoundedProcessRequest] = []
        self.deadlines: list[float | None] = []
        self.events = events

    def run(self, request, *, cancel, deadline) -> BoundedProcessResult:
        self.requests.append(request)
        self.deadlines.append(deadline)
        if self.events is not None:
            self.events.append("parser")
        if cancel is not None and cancel.is_cancelled():
            return BoundedProcessResult(-1, "", "", 0, self.backend, canceled=True)
        timeout = request.timeout_seconds
        if deadline is not None:
            timeout = min(timeout, max(0.001, deadline - time.monotonic()))
        started = time.monotonic()
        process = subprocess.Popen(
            request.argv,
            cwd=request.cwd,
            env=dict(request.environment),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            stdout, stderr = process.communicate()
            timed_out = True
        duration_ms = int((time.monotonic() - started) * 1_000)
        output_truncated = len(stdout) + len(stderr) > request.output_bytes
        stdout = stdout[: request.output_bytes]
        stderr = stderr[: request.output_bytes]
        return BoundedProcessResult(
            process.returncode,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
            duration_ms,
            self.backend,
            timed_out=timed_out,
            output_truncated=output_truncated,
        )
