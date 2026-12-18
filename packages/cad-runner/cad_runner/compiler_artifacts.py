"""Freeze compiler artifacts and record their byte-level footprints.

This module deliberately knows nothing about CadQuery shapes, geometry
measurements, or verifier behavior.  It operates only on the serialized bytes
written by the compiler.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import stat
import time
from dataclasses import dataclass
from pathlib import Path

_ARTIFACT_FILENAMES = ("raw_geometry.step", "raw_geometry.stl")
_METADATA_FILENAME = "compilation_metadata.json"
_METADATA_TEMP_PREFIX = f".{_METADATA_FILENAME}."
_READ_ONLY_MODE = 0o444
_READ_ONLY_DIRECTORY_MODE = 0o555
_HASH_CHUNK_SIZE = 1024 * 1024
_METADATA_SCHEMA_VERSION = 1
MAX_ARTIFACT_BYTES = 512 * 1024 * 1024


class ArtifactFinalizationError(RuntimeError):
    """Raised when compiler output cannot be safely hashed and frozen."""


@dataclass(frozen=True, slots=True)
class FileFootprint:
    """The byte-level identity of one serialized compiler artifact."""

    sha256: str
    size_bytes: int

    def as_metadata(self) -> dict[str, int | str]:
        """Return the canonical JSON representation of this footprint."""

        return {"sha256": self.sha256, "size_bytes": self.size_bytes}


@dataclass(frozen=True, slots=True)
class _OpenedArtifact:
    filename: str
    descriptor: int
    device: int
    inode: int
    modified_ns: int
    footprint: FileFootprint


def finalize_compilation_artifacts(
    stage_directory: str | os.PathLike[str],
    *,
    started_at_ns: int,
    finished_at_ns: int | None = None,
    duration_ns: int | None = None,
) -> dict[str, object]:
    """Hash, freeze, and describe the compiler's fixed output artifacts.

    ``started_at_ns`` and ``finished_at_ns`` are Unix timestamps from
    :func:`time.time_ns`.  ``duration_ns`` may be supplied from a monotonic
    clock; otherwise it falls back to Unix timestamp subtraction.  When
    ``finished_at_ns`` is omitted, the completion timestamp is captured
    immediately before finalization.  The returned value is exactly the object
    serialized to ``compilation_metadata.json``.

    The stage directory and artifact files are opened without following final
    symlinks.  Each artifact must be a stable regular file and is made read-only
    on the same file descriptor whose bytes were hashed.
    """

    start_ns = _validate_timestamp("started_at_ns", started_at_ns)
    finish_ns = _validate_timestamp(
        "finished_at_ns", time.time_ns() if finished_at_ns is None else finished_at_ns
    )
    if finish_ns < start_ns:
        raise ValueError("finished_at_ns must not precede started_at_ns")
    elapsed_ns = (
        finish_ns - start_ns
        if duration_ns is None
        else _validate_timestamp("duration_ns", duration_ns)
    )

    stage_path = Path(stage_directory)
    directory_fd = _open_directory_without_symlinks(stage_path)
    try:
        _assert_stage_contents_exact(directory_fd, set(_ARTIFACT_FILENAMES))
        opened: list[_OpenedArtifact] = []
        metadata_file: _OpenedArtifact | None = None
        try:
            for filename in _ARTIFACT_FILENAMES:
                opened.append(_open_and_hash_at(directory_fd, filename))
            for artifact in opened:
                _freeze_open_artifact(directory_fd, artifact)
            footprints = {
                artifact.filename: artifact.footprint.as_metadata()
                for artifact in opened
            }
            metadata: dict[str, object] = {
                "artifacts": footprints,
                "bounding_box_mm": None,
                "measurements_performed": False,
                "schema_version": _METADATA_SCHEMA_VERSION,
                "timing": {
                    "duration_ns": elapsed_ns,
                    "finished_at_unix_ns": finish_ns,
                    "started_at_unix_ns": start_ns,
                },
            }
            metadata_file = _write_metadata_atomically(directory_fd, metadata)
            try:
                os.fchmod(directory_fd, _READ_ONLY_DIRECTORY_MODE)
                os.fsync(directory_fd)
            except OSError as exc:
                raise ArtifactFinalizationError(
                    f"cannot freeze compiler stage directory: {exc}"
                ) from exc
            _final_verification_barrier(
                directory_fd,
                (*opened, metadata_file),
            )
            return metadata
        finally:
            if metadata_file is not None:
                os.close(metadata_file.descriptor)
            for artifact in opened:
                os.close(artifact.descriptor)
    finally:
        os.close(directory_fd)


def _validate_timestamp(name: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer nanosecond value")
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return value


def _open_directory_without_symlinks(path: Path) -> int:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_DIRECTORY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        directory_fd = os.open(path, flags)
    except OSError as exc:
        raise ArtifactFinalizationError(
            f"cannot securely open compiler stage directory {path!s}: {exc}"
        ) from exc

    try:
        if not stat.S_ISDIR(os.fstat(directory_fd).st_mode):
            raise ArtifactFinalizationError(
                f"compiler stage path is not a directory: {path!s}"
            )
    except BaseException:
        os.close(directory_fd)
        raise
    return directory_fd


def _assert_stage_contents_exact(
    directory_fd: int, expected_names: set[str]
) -> None:
    try:
        actual_names: set[str] = set()
        with os.scandir(directory_fd) as entries:
            for entry in entries:
                actual_names.add(entry.name)
                if len(actual_names) > len(expected_names):
                    break
    except OSError as exc:
        raise ArtifactFinalizationError(
            f"cannot inspect compiler stage contents: {exc}"
        ) from exc

    missing = sorted(expected_names - actual_names)
    unexpected = sorted(actual_names - expected_names)
    if missing or unexpected:
        details = []
        if missing:
            details.append(f"missing={missing!r}")
        if unexpected:
            details.append(f"unexpected={unexpected!r}")
        raise ArtifactFinalizationError(
            "compiler stage must contain exactly the required artifacts; "
            + ", ".join(details)
        )


def _hash_exact(
    descriptor: int,
    *,
    expected_size: int,
    filename: str,
    phase: str,
) -> FileFootprint:
    """Hash exactly the admitted byte count plus one bounded growth probe."""

    os.lseek(descriptor, 0, os.SEEK_SET)
    digest = hashlib.sha256()
    remaining = expected_size
    while remaining:
        chunk = os.read(descriptor, min(_HASH_CHUNK_SIZE, remaining))
        if not chunk:
            raise ArtifactFinalizationError(
                f"compiler artifact changed while {phase}: {filename}"
            )
        digest.update(chunk)
        remaining -= len(chunk)
    if os.read(descriptor, 1):
        raise ArtifactFinalizationError(
            f"compiler artifact changed while {phase}: {filename}"
        )
    return FileFootprint(sha256=digest.hexdigest(), size_bytes=expected_size)


def _open_and_hash_at(directory_fd: int, filename: str) -> _OpenedArtifact:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    try:
        artifact_fd = os.open(filename, flags, dir_fd=directory_fd)
    except OSError as exc:
        raise ArtifactFinalizationError(
            f"cannot securely open compiler artifact {filename}: {exc}"
        ) from exc

    try:
        before = os.fstat(artifact_fd)
        if not stat.S_ISREG(before.st_mode):
            raise ArtifactFinalizationError(
                f"compiler artifact is not a regular file: {filename}"
            )
        if before.st_nlink != 1:
            raise ArtifactFinalizationError(
                f"compiler artifact must have exactly one hard link: {filename}"
            )
        if before.st_size == 0:
            raise ArtifactFinalizationError(
                f"compiler artifact must not be empty: {filename}"
            )
        if before.st_size > MAX_ARTIFACT_BYTES:
            raise ArtifactFinalizationError(
                "compiler artifact exceeds the byte limit "
                f"{MAX_ARTIFACT_BYTES}: {filename}"
            )

        footprint = _hash_exact(
            artifact_fd,
            expected_size=before.st_size,
            filename=filename,
            phase="it was being hashed",
        )

        after = os.fstat(artifact_fd)
        identity_before = (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        )
        identity_after = (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        )
        if (
            identity_after != identity_before
            or after.st_nlink != 1
        ):
            raise ArtifactFinalizationError(
                f"compiler artifact changed while it was being hashed: {filename}"
            )

        return _OpenedArtifact(
            filename=filename,
            descriptor=artifact_fd,
            device=after.st_dev,
            inode=after.st_ino,
            modified_ns=after.st_mtime_ns,
            footprint=footprint,
        )
    except ArtifactFinalizationError:
        os.close(artifact_fd)
        raise
    except OSError as exc:
        os.close(artifact_fd)
        raise ArtifactFinalizationError(
            f"cannot hash compiler artifact {filename}: {exc}"
        ) from exc
    except BaseException:
        os.close(artifact_fd)
        raise


def _freeze_open_artifact(
    directory_fd: int, artifact: _OpenedArtifact
) -> None:
    try:
        _assert_open_file_identity(directory_fd, artifact, expected_mode=None)
        os.fchmod(artifact.descriptor, _READ_ONLY_MODE)
        os.fsync(artifact.descriptor)
        _verify_open_file(
            directory_fd,
            artifact,
            phase="it was being frozen",
        )
    except ArtifactFinalizationError:
        raise
    except OSError as exc:
        raise ArtifactFinalizationError(
            f"cannot freeze compiler artifact {artifact.filename}: {exc}"
        ) from exc


def _assert_open_file_identity(
    directory_fd: int,
    opened_file: _OpenedArtifact,
    *,
    expected_mode: int | None,
) -> None:
    descriptor_info = os.fstat(opened_file.descriptor)
    directory_entry = os.stat(
        opened_file.filename,
        dir_fd=directory_fd,
        follow_symlinks=False,
    )
    if (
        not stat.S_ISREG(descriptor_info.st_mode)
        or not stat.S_ISREG(directory_entry.st_mode)
        or descriptor_info.st_dev != opened_file.device
        or descriptor_info.st_ino != opened_file.inode
        or directory_entry.st_dev != opened_file.device
        or directory_entry.st_ino != opened_file.inode
        or descriptor_info.st_nlink != 1
        or directory_entry.st_nlink != 1
        or descriptor_info.st_size != opened_file.footprint.size_bytes
        or directory_entry.st_size != opened_file.footprint.size_bytes
        or descriptor_info.st_mtime_ns != opened_file.modified_ns
        or directory_entry.st_mtime_ns != opened_file.modified_ns
        or (
            expected_mode is not None
            and (
                stat.S_IMODE(descriptor_info.st_mode) != expected_mode
                or stat.S_IMODE(directory_entry.st_mode) != expected_mode
            )
        )
    ):
        raise ArtifactFinalizationError(
            "compiler artifact path changed during finalization: "
            f"{opened_file.filename}"
        )


def _verify_open_file(
    directory_fd: int,
    opened_file: _OpenedArtifact,
    *,
    phase: str,
) -> None:
    footprint = _hash_exact(
        opened_file.descriptor,
        expected_size=opened_file.footprint.size_bytes,
        filename=opened_file.filename,
        phase=phase,
    )
    if footprint.sha256 != opened_file.footprint.sha256:
        raise ArtifactFinalizationError(
            f"compiler artifact changed while {phase}: {opened_file.filename}"
        )
    _assert_open_file_identity(
        directory_fd,
        opened_file,
        expected_mode=_READ_ONLY_MODE,
    )


def _final_verification_barrier(
    directory_fd: int,
    opened_files: tuple[_OpenedArtifact, ...],
) -> None:
    expected_names = {opened_file.filename for opened_file in opened_files}
    _assert_stage_contents_exact(directory_fd, expected_names)
    for opened_file in opened_files:
        _verify_open_file(
            directory_fd,
            opened_file,
            phase="it was being finally verified",
        )
    _assert_stage_contents_exact(directory_fd, expected_names)
    for opened_file in opened_files:
        _assert_open_file_identity(
            directory_fd,
            opened_file,
            expected_mode=_READ_ONLY_MODE,
        )


def _write_metadata_atomically(
    directory_fd: int, metadata: dict[str, object]
) -> _OpenedArtifact:
    try:
        serialized = (
            json.dumps(
                metadata,
                allow_nan=False,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ArtifactFinalizationError(
            f"compilation metadata is not canonical JSON: {exc}"
        ) from exc

    temporary_name = f"{_METADATA_TEMP_PREFIX}{secrets.token_hex(16)}.tmp"
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL
    flags |= getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    metadata_fd: int | None = None
    temporary_created = False
    try:
        metadata_fd = os.open(
            temporary_name,
            flags,
            0o600,
            dir_fd=directory_fd,
        )
        temporary_created = True
        view = memoryview(serialized)
        while view:
            written = os.write(metadata_fd, view)
            if written == 0:
                raise OSError("short write while serializing compilation metadata")
            view = view[written:]
        os.fchmod(metadata_fd, _READ_ONLY_MODE)
        os.fsync(metadata_fd)
        metadata_info = os.fstat(metadata_fd)

        os.link(
            temporary_name,
            _METADATA_FILENAME,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
            follow_symlinks=False,
        )
        os.unlink(temporary_name, dir_fd=directory_fd)
        temporary_created = False
        directory_entry = os.stat(
            _METADATA_FILENAME,
            dir_fd=directory_fd,
            follow_symlinks=False,
        )
        if (
            not stat.S_ISREG(directory_entry.st_mode)
            or (directory_entry.st_dev, directory_entry.st_ino)
            != (metadata_info.st_dev, metadata_info.st_ino)
            or directory_entry.st_nlink != 1
            or directory_entry.st_size != len(serialized)
            or directory_entry.st_mtime_ns != metadata_info.st_mtime_ns
            or stat.S_IMODE(directory_entry.st_mode) != _READ_ONLY_MODE
        ):
            raise ArtifactFinalizationError(
                f"installed {_METADATA_FILENAME} changed identity"
            )
        os.fsync(directory_fd)
        installed = _OpenedArtifact(
            filename=_METADATA_FILENAME,
            descriptor=metadata_fd,
            device=metadata_info.st_dev,
            inode=metadata_info.st_ino,
            modified_ns=metadata_info.st_mtime_ns,
            footprint=FileFootprint(
                sha256=hashlib.sha256(serialized).hexdigest(),
                size_bytes=len(serialized),
            ),
        )
        metadata_fd = None
        return installed
    except OSError as exc:
        raise ArtifactFinalizationError(
            f"cannot atomically write {_METADATA_FILENAME}: {exc}"
        ) from exc
    finally:
        if metadata_fd is not None:
            os.close(metadata_fd)
        if temporary_created:
            try:
                os.unlink(temporary_name, dir_fd=directory_fd)
            except FileNotFoundError:
                pass


__all__ = [
    "ArtifactFinalizationError",
    "FileFootprint",
    "finalize_compilation_artifacts",
]
