"""Deterministic OpenCascade STEP export for hash-bound CAD artifacts."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .contracts import DomainExecutionError

_MAX_STEP_BYTES = 64 * 1024 * 1024
_FIXED_TIMESTAMP = b"1970-01-01T00:00:00"
_TIMESTAMP = re.compile(
    rb"(FILE_NAME\('Open CASCADE Shape Model',)'[^'\r\n]*'"
)
_PRODUCT_COUNTER = re.compile(
    rb"(Open CASCADE STEP translator \d+(?:\.\d+)*) (\d+(?:\.\d+)*)"
)
_ASSEMBLY_OCCURRENCE = re.compile(
    rb"NEXT_ASSEMBLY_USAGE_OCCURRENCE\('[^'\r\n]*','[^'\r\n]*','"
)


def export_deterministic_step(shape: Any, path: Path) -> None:
    """Export one exact STEP file after removing OCCT process/time metadata.

    OpenCascade writes the current timestamp and process-global transfer counters
    into otherwise identical STEP files.  Those fields are descriptive labels,
    not entity references or geometry.  Normalize only those known OCCT-generated
    fields, atomically replace the file, and leave every geometric byte under the
    normal exact artifact SHA-256 and independent re-import checks.
    """

    import cadquery as cq

    try:
        cq.exporters.export(shape, str(path), exportType="STEP")
    except Exception as exc:
        raise DomainExecutionError("step_export", exc) from exc
    if not path.is_file() or path.is_symlink():
        raise DomainExecutionError("step_export", "STEP export is not a regular file")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise DomainExecutionError("step_export", "STEP export could not be read") from exc
    if not data or len(data) > _MAX_STEP_BYTES:
        raise DomainExecutionError("step_export", "STEP export exceeded its byte bound")
    normalized = canonicalize_occt_step(data)
    if normalized != data:
        _atomic_replace(path, normalized)


def canonicalize_occt_step(data: bytes) -> bytes:
    """Return byte-stable STEP while preserving all geometry and references."""

    if not isinstance(data, bytes) or not data or len(data) > _MAX_STEP_BYTES:
        raise DomainExecutionError("step_determinism", "STEP payload is invalid or oversized")
    normalized, timestamp_count = _TIMESTAMP.subn(
        rb"\1'" + _FIXED_TIMESTAMP + rb"'",
        data,
        count=1,
    )
    if timestamp_count != 1:
        raise DomainExecutionError(
            "step_determinism",
            "OCCT STEP timestamp header was missing or ambiguous",
        )
    product_labels: dict[bytes, int] = {}

    def canonical_product(match: re.Match[bytes]) -> bytes:
        source_label = match.group(2)
        label = product_labels.setdefault(source_label, len(product_labels) + 1)
        return match.group(1) + b" " + str(label).encode()

    normalized, product_count = _PRODUCT_COUNTER.subn(canonical_product, normalized)
    if product_count < 2:
        raise DomainExecutionError(
            "step_determinism",
            "OCCT STEP product labels were missing",
        )
    occurrence = 0

    def canonical_occurrence(_match: re.Match[bytes]) -> bytes:
        nonlocal occurrence
        occurrence += 1
        return f"NEXT_ASSEMBLY_USAGE_OCCURRENCE('{occurrence}','','".encode()

    normalized = _ASSEMBLY_OCCURRENCE.sub(canonical_occurrence, normalized)
    return normalized


def _atomic_replace(path: Path, data: bytes) -> None:
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError as exc:
        raise DomainExecutionError(
            "step_determinism",
            "normalized STEP could not be published",
        ) from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


__all__ = ["canonicalize_occt_step", "export_deterministic_step"]
