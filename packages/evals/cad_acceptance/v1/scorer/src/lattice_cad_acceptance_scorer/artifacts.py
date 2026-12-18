"""Artifact binding, race-resistant reads, and parser dispatch."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from .parsers import PARSERS
from .protocol import (
    ScorerError,
    require_exact_keys,
    require_object,
    require_sha256,
    require_string,
    sha256_bytes,
)

MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
MAX_ARTIFACTS = 256


@dataclass(frozen=True)
class ArtifactRecord:
    artifact_id: str
    kind: str
    media_type: str
    path: str
    sha256: str
    size_bytes: int
    run_id: str
    generation_id: str
    request_sha256: str


class ArtifactStore:
    """Access only declared, identity-bound files beneath one opened root."""

    def __init__(
        self,
        root: str,
        records: list[Any],
        *,
        run_id: str,
        generation_id: str,
        request_sha256: str,
    ):
        if not os.path.isabs(root):
            raise ScorerError("invalid_path", "artifact_root must be absolute")
        try:
            self._root_fd = os.open(
                root,
                os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
            )
        except OSError as exc:
            raise ScorerError("artifact_root_unreadable", "cannot open artifact_root") from exc
        self._records: dict[str, ArtifactRecord] = {}
        self._bytes: dict[str, bytes] = {}
        self._parsed: dict[tuple[str, str], Any] = {}
        try:
            self._load_records(
                records,
                run_id=run_id,
                generation_id=generation_id,
                request_sha256=request_sha256,
            )
        except Exception:
            os.close(self._root_fd)
            raise

    def close(self) -> None:
        if self._root_fd >= 0:
            os.close(self._root_fd)
            self._root_fd = -1

    def __enter__(self) -> ArtifactStore:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def parse(self, artifact_id: str, parser_name: str) -> Any:
        record = self._records.get(artifact_id)
        if record is None:
            raise ScorerError("undeclared_artifact", f"artifact {artifact_id!r} is not declared")
        parser = PARSERS.get(parser_name)
        if parser is None:
            raise ScorerError("unsupported_parser", f"parser {parser_name!r} is not supported")
        key = (artifact_id, parser_name)
        if key not in self._parsed:
            self._parsed[key] = parser(self.read(artifact_id), record.path)
        return self._parsed[key]

    def read(self, artifact_id: str) -> bytes:
        record = self._records[artifact_id]
        if artifact_id in self._bytes:
            return self._bytes[artifact_id]
        data = self._read_relative(record.path)
        if len(data) != record.size_bytes:
            raise ScorerError(
                "artifact_size_mismatch",
                f"artifact {artifact_id!r} size does not match declaration",
            )
        if sha256_bytes(data) != record.sha256:
            raise ScorerError(
                "artifact_hash_mismatch",
                f"artifact {artifact_id!r} SHA-256 does not match declaration",
            )
        self._bytes[artifact_id] = data
        return data

    def verify_all(self) -> None:
        for artifact_id in sorted(self._records):
            self.read(artifact_id)

    def _load_records(
        self,
        values: list[Any],
        *,
        run_id: str,
        generation_id: str,
        request_sha256: str,
    ) -> None:
        if not isinstance(values, list) or not values or len(values) > MAX_ARTIFACTS:
            raise ScorerError("invalid_schema", "artifacts must be a non-empty bounded array")
        paths: set[str] = set()
        expected_keys = {
            "artifact_id",
            "generation_id",
            "kind",
            "media_type",
            "path",
            "request_sha256",
            "run_id",
            "sha256",
            "size_bytes",
        }
        for index, value in enumerate(values):
            source = f"artifacts[{index}]"
            item = require_object(value, source=source)
            require_exact_keys(item, expected_keys, source=source)
            record = ArtifactRecord(
                artifact_id=require_string(item["artifact_id"], field=f"{source}.artifact_id"),
                kind=require_string(item["kind"], field=f"{source}.kind"),
                media_type=require_string(item["media_type"], field=f"{source}.media_type"),
                path=_validate_relative_path(item["path"], field=f"{source}.path"),
                sha256=require_sha256(item["sha256"], field=f"{source}.sha256"),
                size_bytes=_require_size(item["size_bytes"], field=f"{source}.size_bytes"),
                run_id=require_string(item["run_id"], field=f"{source}.run_id"),
                generation_id=require_string(
                    item["generation_id"], field=f"{source}.generation_id"
                ),
                request_sha256=require_sha256(
                    item["request_sha256"], field=f"{source}.request_sha256"
                ),
            )
            if record.artifact_id in self._records:
                raise ScorerError("duplicate_artifact", f"duplicate artifact ID {record.artifact_id!r}")
            if record.path in paths:
                raise ScorerError("duplicate_artifact", f"duplicate artifact path {record.path!r}")
            if (
                record.run_id != run_id
                or record.generation_id != generation_id
                or record.request_sha256 != request_sha256
            ):
                raise ScorerError(
                    "stale_artifact_binding",
                    f"artifact {record.artifact_id!r} does not match request identity",
                )
            self._records[record.artifact_id] = record
            paths.add(record.path)

    def _read_relative(self, path: str) -> bytes:
        parts = path.split("/")
        directory_fd = os.dup(self._root_fd)
        file_fd = -1
        try:
            for part in parts[:-1]:
                next_fd = os.open(
                    part,
                    os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=directory_fd,
                )
                os.close(directory_fd)
                directory_fd = next_fd
            file_fd = os.open(
                parts[-1],
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=directory_fd,
            )
            before = os.fstat(file_fd)
            if not stat.S_ISREG(before.st_mode):
                raise ScorerError("invalid_artifact", f"artifact {path!r} is not a regular file")
            if before.st_size > MAX_ARTIFACT_BYTES:
                raise ScorerError("artifact_too_large", f"artifact {path!r} exceeds size limit")
            chunks: list[bytes] = []
            remaining = MAX_ARTIFACT_BYTES + 1
            while remaining:
                chunk = os.read(file_fd, min(remaining, 256 * 1024))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            data = b"".join(chunks)
            after = os.fstat(file_fd)
            if _identity(before) != _identity(after) or len(data) != before.st_size:
                raise ScorerError("artifact_changed", f"artifact {path!r} changed while read")
            return data
        except ScorerError:
            raise
        except OSError as exc:
            raise ScorerError("artifact_unreadable", f"cannot safely read artifact {path!r}") from exc
        finally:
            if file_fd >= 0:
                os.close(file_fd)
            os.close(directory_fd)


def _validate_relative_path(value: Any, *, field: str) -> str:
    path = require_string(value, field=field, max_length=1024)
    pure = PurePosixPath(path)
    if (
        pure.is_absolute()
        or "\\" in path
        or path.startswith("/")
        or any(part in {"", ".", ".."} for part in path.split("/"))
    ):
        raise ScorerError("invalid_path", f"{field} is not a safe relative POSIX path")
    return path


def _require_size(value: Any, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_ARTIFACT_BYTES:
        raise ScorerError("invalid_schema", f"{field} must be a bounded non-negative integer")
    return value


def _identity(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns)
