"""Single-request, single-result process interface."""

from __future__ import annotations

import argparse
import os
import tempfile
from pathlib import Path

from .protocol import (
    MAX_CONTROL_BYTES,
    ScorerError,
    canonical_json_bytes,
    read_control_file,
    strict_json_loads,
)
from .scorer import error_result, internal_error_result, score_request


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score finalized CAD acceptance evidence")
    parser.add_argument("--request", required=True, help="absolute request JSON path")
    parser.add_argument("--output", required=True, help="absolute result JSON path")
    args = parser.parse_args(argv)
    exit_code = 0
    try:
        request_data = read_control_file(args.request, expected_sha256=None, source="request")
        if len(request_data) > MAX_CONTROL_BYTES:
            raise ScorerError("control_file_too_large", "request exceeds size limit")
        result = score_request(strict_json_loads(request_data, source="request"))
    except ScorerError as exc:
        result = error_result(exc)
        exit_code = 2
    except BaseException:
        # The public protocol never emits a traceback or exception representation.
        result = internal_error_result()
        exit_code = 3
    try:
        _write_result(Path(args.output), canonical_json_bytes(result))
    except OSError:
        return 4
    return exit_code


def _write_result(path: Path, data: bytes) -> None:
    if not path.is_absolute():
        raise OSError("output path must be absolute")
    path.parent.mkdir(parents=False, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
