"""Cryptographic admission, reporting, and audit ledger for split verification."""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import secrets
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence


RAW_GEOMETRY_FILENAME = "raw_geometry.step"
COMPILATION_METADATA_FILENAME = "compilation_metadata.json"
VALIDATION_REPORT_FILENAME = "validation_report.json"
VALIDATION_LEDGER_FILENAME = "validation_ledger.jsonl"
MAX_METADATA_BYTES = 2 * 1024 * 1024
MAX_GEOMETRY_BYTES = 64 * 1024 * 1024
MAX_LEDGER_BYTES = 64 * 1024 * 1024
MAX_REPORT_BYTES = 16 * 1024 * 1024
MAX_CHECKS = 4096
MAX_RUN_CONFIG_BYTES = 256 * 1024
MAX_EVIDENCE_DEPTH = 32
MAX_EVIDENCE_NODES = 100_000
MAX_EVIDENCE_CONTAINER_ITEMS = 4096
MAX_EVIDENCE_STRING_BYTES = 8 * 1024 * 1024
MAX_EVIDENCE_ABSOLUTE_NUMBER = 100_000_000_000_000_000_000
MAX_LEDGER_RECORD_BYTES = 2048
_MAX_DIRECTORY_ANCESTRY_DEPTH = 1024
_MAX_PATH_BYTES = 4096
_UINT64_MAX = (1 << 64) - 1
_CHUNK_SIZE = 1024 * 1024
_SHA256_LENGTH = 64
_ZERO_SHA256 = "0" * _SHA256_LENGTH
_METADATA_KEYS = {
    "artifacts",
    "bounding_box_mm",
    "measurements_performed",
    "schema_version",
    "timing",
}
_ARTIFACT_KEYS = {"raw_geometry.step", "raw_geometry.stl"}
_FOOTPRINT_KEYS = {"sha256", "size_bytes"}
_TIMING_KEYS = {
    "duration_ns",
    "finished_at_unix_ns",
    "started_at_unix_ns",
}
_LEDGER_PAYLOAD_KEYS = {
    "decision",
    "geometry_sha256",
    "metadata_sha256",
    "previous_record_sha256",
    "report_sha256",
    "schema_version",
}
_LEDGER_RECORD_KEYS = _LEDGER_PAYLOAD_KEYS | {"record_sha256"}
_LEDGER_APPEND_KEYS = _LEDGER_PAYLOAD_KEYS - {"previous_record_sha256"}
_CHECK_KEYS = {
    "fail_coordinate_mm",
    "id",
    "kind",
    "measured",
    "requirement",
    "severity",
    "status",
    "target",
}
_CHECK_KINDS = {
    "boundary",
    "bounding_box",
    "clash_clearance",
    "hole",
    "validation_error",
    "volume",
    "wall_thickness",
}
_BOUNDING_BOX_KEYS = {
    "x_max",
    "x_min",
    "x_size",
    "y_max",
    "y_min",
    "y_size",
    "z_max",
    "z_min",
    "z_size",
}
_RUN_CONFIG_KEYS = {"constraints", "hole_probes", "wall_probes"}
_RUN_CONFIG_CANONICALIZATION = "lattice-run-config-json-v1"
_DEFAULT_RUN_CONFIG_SNAPSHOT = (
    b'{"constraints":{},"hole_probes":[],"wall_probes":[]}'
)
_BUILTIN_PATH_TYPE = type(Path())


class ValidationAuditError(RuntimeError):
    """Base class for fail-closed validation audit errors."""


class MetadataValidationError(ValidationAuditError):
    """Compilation metadata is absent, malformed, or unsupported."""


class SignatureVerificationError(ValidationAuditError):
    """Frozen STEP bytes do not match their compilation signature."""


class GeometryLoadError(ValidationAuditError):
    """The admitted STEP could not be independently loaded."""


class ValidationReportError(ValidationAuditError):
    """A validation decision or its report is malformed or cannot be written."""


class ValidationLedgerError(ValidationAuditError):
    """The append-only approval ledger is malformed or cannot be extended."""


class _IndeterminateLedgerError(ValidationLedgerError):
    """A ledger write may have committed and must retain its linked report."""


def _is_finite_real(value: object) -> bool:
    if type(value) not in {int, float}:
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


@dataclass(frozen=True, slots=True)
class VerifiedGeometry:
    """Byte-level identity admitted before any geometry importer executes."""

    raw_geometry_path: Path
    metadata_path: Path
    artifact_directory_identity: tuple[int, int]
    geometry_sha256: str
    geometry_size_bytes: int
    metadata_sha256: str
    metadata_size_bytes: int
    metadata_schema_version: int

    def signature_links(self) -> dict[str, Any]:
        return {
            "compilation_metadata": {
                "path": COMPILATION_METADATA_FILENAME,
                "schema_version": self.metadata_schema_version,
                "sha256": self.metadata_sha256,
                "size_bytes": self.metadata_size_bytes,
            },
            "raw_geometry": {
                "path": RAW_GEOMETRY_FILENAME,
                "sha256": self.geometry_sha256,
                "size_bytes": self.geometry_size_bytes,
            },
        }


def _require_exact_verified_geometry(value: object) -> VerifiedGeometry:
    """Reject forged record fields before equality or signature dispatch."""

    if type(value) is not VerifiedGeometry:
        raise TypeError("verified geometry evidence is required")
    verified = value
    if (
        type(verified.raw_geometry_path) is not _BUILTIN_PATH_TYPE
        or type(verified.metadata_path) is not _BUILTIN_PATH_TYPE
        or not verified.raw_geometry_path.is_absolute()
        or not verified.metadata_path.is_absolute()
        or verified.raw_geometry_path.name != RAW_GEOMETRY_FILENAME
        or verified.metadata_path.name != COMPILATION_METADATA_FILENAME
        or verified.raw_geometry_path.parent != verified.metadata_path.parent
        or type(verified.artifact_directory_identity) is not tuple
        or len(verified.artifact_directory_identity) != 2
        or any(
            type(component) is not int or component < 0
            for component in verified.artifact_directory_identity
        )
        or type(verified.geometry_sha256) is not str
        or not _is_sha256(verified.geometry_sha256)
        or type(verified.geometry_size_bytes) is not int
        or not 0 < verified.geometry_size_bytes <= MAX_GEOMETRY_BYTES
        or type(verified.metadata_sha256) is not str
        or not _is_sha256(verified.metadata_sha256)
        or type(verified.metadata_size_bytes) is not int
        or not 0 < verified.metadata_size_bytes <= MAX_METADATA_BYTES
        or type(verified.metadata_schema_version) is not int
        or verified.metadata_schema_version != 1
    ):
        raise TypeError("verified geometry evidence is malformed")
    return verified


def _builtin_path(
    value: object,
    *,
    label: str,
    error_type: type[ValidationAuditError],
) -> Path:
    """Normalize a bounded built-in path without custom ``__fspath__`` calls."""

    if type(value) is str:
        raw_path = value
    elif type(value) is _BUILTIN_PATH_TYPE:
        raw_path = os.fspath(value)
    else:
        raise error_type(
            f"{label} must be a built-in string or concrete Path"
        )
    try:
        encoded = raw_path.encode("utf-8")
    except UnicodeError as exc:
        raise error_type(f"{label} is not valid UTF-8") from exc
    if not encoded or len(encoded) > _MAX_PATH_BYTES or b"\x00" in encoded:
        raise error_type(f"{label} is malformed or exceeds its limit")
    return Path(raw_path)


def _absolute_builtin_path(value: object, *, label: str) -> Path:
    path = _builtin_path(
        value,
        label=label,
        error_type=MetadataValidationError,
    )
    return Path(os.path.abspath(path))


def _is_sha256(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == _SHA256_LENGTH
        and all(character in "0123456789abcdef" for character in value)
    )


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(pairs) > MAX_EVIDENCE_CONTAINER_ITEMS:
        raise ValueError("JSON object exceeds the per-container item limit")
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _standard_json(raw: bytes, *, label: str) -> Any:
    try:
        return json.loads(
            raw,
            object_pairs_hook=_unique_object,
            parse_constant=lambda token: (_ for _ in ()).throw(
                ValueError(f"non-standard JSON number {token}")
            ),
        )
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise MetadataValidationError(f"{label} is not bounded standard JSON") from exc


def _read_regular_file(
    path: Path,
    *,
    label: str,
    maximum_bytes: int,
    include_bytes: bool,
    directory_descriptor: int | None = None,
    required_mode: int | None = None,
) -> tuple[str, int, bytes | None]:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    try:
        if directory_descriptor is None:
            descriptor = os.open(path, flags)
        else:
            descriptor = os.open(path.name, flags, dir_fd=directory_descriptor)
    except OSError as exc:
        raise ValidationAuditError(f"cannot securely open {label}") from exc
    chunks: list[bytes] = []
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise ValidationAuditError(f"{label} must be a regular file")
        if required_mode is not None and (
            before.st_nlink != 1
            or stat.S_IMODE(before.st_mode) != required_mode
        ):
            raise ValidationAuditError(
                f"{label} must be a frozen single-link regular file"
            )
        if before.st_size <= 0 or before.st_size > maximum_bytes:
            raise ValidationAuditError(
                f"{label} must be 1..{maximum_bytes} bytes"
            )
        digest = hashlib.sha256()
        size = 0
        while chunk := os.read(descriptor, _CHUNK_SIZE):
            size += len(chunk)
            if size > maximum_bytes:
                raise ValidationAuditError(f"{label} exceeds its byte limit")
            digest.update(chunk)
            if include_bytes:
                chunks.append(chunk)
        after = os.fstat(descriptor)
        identity_before = (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
            before.st_mode,
            before.st_nlink,
        )
        identity_after = (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
            after.st_mode,
            after.st_nlink,
        )
        if identity_after != identity_before or size != after.st_size:
            raise ValidationAuditError(f"{label} changed while it was being read")
        return digest.hexdigest(), size, b"".join(chunks) if include_bytes else None
    except ValidationAuditError:
        raise
    except OSError as exc:
        raise ValidationAuditError(f"cannot securely read {label}") from exc
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def _validated_metadata(raw: bytes) -> tuple[str, int]:
    payload = _standard_json(raw, label=COMPILATION_METADATA_FILENAME)
    if not isinstance(payload, dict) or set(payload) != _METADATA_KEYS:
        raise MetadataValidationError(
            "compilation metadata has missing or unexpected top-level fields"
        )
    if type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
        raise MetadataValidationError("unsupported compilation metadata schema")
    if payload.get("bounding_box_mm") is not None:
        raise MetadataValidationError(
            "compiler metadata must not contain geometry measurements"
        )
    if payload.get("measurements_performed") is not False:
        raise MetadataValidationError(
            "compiler metadata must declare measurements_performed=false"
        )

    artifacts = payload.get("artifacts")
    if not isinstance(artifacts, dict) or set(artifacts) != _ARTIFACT_KEYS:
        raise MetadataValidationError(
            "compilation metadata must bind the exact STEP and STL artifacts"
        )
    for name in sorted(_ARTIFACT_KEYS):
        footprint = artifacts[name]
        if not isinstance(footprint, dict) or set(footprint) != _FOOTPRINT_KEYS:
            raise MetadataValidationError(f"metadata footprint for {name} is malformed")
        if not _is_sha256(footprint.get("sha256")):
            raise MetadataValidationError(f"metadata digest for {name} is invalid")
        size = footprint.get("size_bytes")
        if (
            isinstance(size, bool)
            or not isinstance(size, int)
            or size <= 0
            or size > MAX_GEOMETRY_BYTES
        ):
            raise MetadataValidationError(f"metadata size for {name} is invalid")

    timing = payload.get("timing")
    if not isinstance(timing, dict) or set(timing) != _TIMING_KEYS:
        raise MetadataValidationError("compilation metadata timing is malformed")
    if any(
        type(timing[key]) is not int
        or timing[key] < 0
        or timing[key] > _UINT64_MAX
        for key in _TIMING_KEYS
    ):
        raise MetadataValidationError(
            "compilation metadata timing must contain uint64 values"
        )
    if timing["finished_at_unix_ns"] < timing["started_at_unix_ns"] or timing[
        "duration_ns"
    ] != timing["finished_at_unix_ns"] - timing["started_at_unix_ns"]:
        raise MetadataValidationError("compilation metadata timing is inconsistent")

    step = artifacts[RAW_GEOMETRY_FILENAME]
    return step["sha256"], step["size_bytes"]


def _validate_artifact_names(
    raw_geometry_path: Path,
    metadata_path: Path,
) -> None:
    if raw_geometry_path.name != RAW_GEOMETRY_FILENAME:
        raise MetadataValidationError(
            f"geometry input must be named {RAW_GEOMETRY_FILENAME}"
        )
    if metadata_path.name != COMPILATION_METADATA_FILENAME:
        raise MetadataValidationError(
            f"metadata input must be named {COMPILATION_METADATA_FILENAME}"
        )


def _open_artifact_directory_pair(
    raw_geometry_path: Path,
    metadata_path: Path,
) -> int:
    """Open one authoritative inode shared by both artifact parent paths."""

    _validate_artifact_names(raw_geometry_path, metadata_path)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_DIRECTORY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    raw_descriptor: int | None = None
    metadata_descriptor: int | None = None
    try:
        raw_descriptor = os.open(raw_geometry_path.parent, flags)
        metadata_descriptor = os.open(metadata_path.parent, flags)
        raw_parent = os.fstat(raw_descriptor)
        metadata_parent = os.fstat(metadata_descriptor)
        if (
            not stat.S_ISDIR(raw_parent.st_mode)
            or not stat.S_ISDIR(metadata_parent.st_mode)
            or (raw_parent.st_dev, raw_parent.st_ino)
            != (metadata_parent.st_dev, metadata_parent.st_ino)
        ):
            raise MetadataValidationError(
                "raw geometry and compilation metadata must be sibling artifacts"
            )
        return raw_descriptor
    except MetadataValidationError:
        if raw_descriptor is not None:
            try:
                os.close(raw_descriptor)
            except OSError:
                pass
        raise
    except OSError as exc:
        if raw_descriptor is not None:
            try:
                os.close(raw_descriptor)
            except OSError:
                pass
        raise MetadataValidationError(
            "verification input directory is unavailable"
        ) from exc
    finally:
        if metadata_descriptor is not None:
            try:
                os.close(metadata_descriptor)
            except OSError:
                pass


def _acquire_artifact_directory_descriptor(
    raw_geometry_path: Path,
    metadata_path: Path,
    supplied_descriptor: int | None,
) -> tuple[int, tuple[int, int]]:
    """Return an owned artifact dirfd without taking ownership of caller fds."""

    _validate_artifact_names(raw_geometry_path, metadata_path)
    try:
        if supplied_descriptor is None:
            descriptor = _open_artifact_directory_pair(
                raw_geometry_path,
                metadata_path,
            )
        else:
            if type(supplied_descriptor) is not int or supplied_descriptor < 0:
                raise OSError("artifact directory descriptor is invalid")
            descriptor = os.dup(supplied_descriptor)
            os.set_inheritable(descriptor, False)
        opened = os.fstat(descriptor)
        if not stat.S_ISDIR(opened.st_mode):
            raise OSError("artifact descriptor is not a directory")
        return descriptor, (opened.st_dev, opened.st_ino)
    except MetadataValidationError:
        raise
    except OSError as exc:
        if "descriptor" in locals():
            try:
                os.close(descriptor)
            except OSError:
                pass
        raise MetadataValidationError(
            "verification input directory descriptor is unavailable"
        ) from exc


def _verify_frozen_geometry_at(
    raw_geometry_path: Path,
    metadata_path: Path,
    directory_descriptor: int,
) -> VerifiedGeometry:
    """Verify a frozen pair relative to one already-admitted directory inode."""

    opened = os.fstat(directory_descriptor)
    if (
        not stat.S_ISDIR(opened.st_mode)
        or stat.S_IMODE(opened.st_mode) != 0o555
    ):
        raise MetadataValidationError(
            "verification input directory must be frozen read-only"
        )
    artifact_directory_identity = opened.st_dev, opened.st_ino
    directory_state = (
        opened.st_dev,
        opened.st_ino,
        opened.st_mode,
        opened.st_nlink,
        opened.st_mtime_ns,
        opened.st_ctime_ns,
    )
    metadata_sha256, metadata_size, metadata_bytes = _read_regular_file(
        metadata_path,
        label=COMPILATION_METADATA_FILENAME,
        maximum_bytes=MAX_METADATA_BYTES,
        include_bytes=True,
        directory_descriptor=directory_descriptor,
        required_mode=0o444,
    )
    assert metadata_bytes is not None
    expected_sha256, expected_size = _validated_metadata(metadata_bytes)
    geometry_sha256, geometry_size, _ = _read_regular_file(
        raw_geometry_path,
        label=RAW_GEOMETRY_FILENAME,
        maximum_bytes=MAX_GEOMETRY_BYTES,
        include_bytes=False,
        directory_descriptor=directory_descriptor,
        required_mode=0o444,
    )
    if geometry_size != expected_size:
        raise SignatureVerificationError(
            "raw_geometry.step byte count does not match compilation metadata"
        )
    if geometry_sha256 != expected_sha256:
        raise SignatureVerificationError(
            "raw_geometry.step SHA-256 does not match compilation metadata"
        )
    after = os.fstat(directory_descriptor)
    if (
        (
            after.st_dev,
            after.st_ino,
            after.st_mode,
            after.st_nlink,
            after.st_mtime_ns,
            after.st_ctime_ns,
        )
        != directory_state
        or stat.S_IMODE(after.st_mode) != 0o555
    ):
        raise MetadataValidationError(
            "verification input directory changed while artifacts were read"
        )
    return VerifiedGeometry(
        raw_geometry_path=raw_geometry_path,
        metadata_path=metadata_path,
        artifact_directory_identity=artifact_directory_identity,
        geometry_sha256=geometry_sha256,
        geometry_size_bytes=geometry_size,
        metadata_sha256=metadata_sha256,
        metadata_size_bytes=metadata_size,
        metadata_schema_version=1,
    )


def _require_verified_geometry_at(
    verified: VerifiedGeometry,
    directory_descriptor: int,
    *,
    message: str,
) -> None:
    """Re-certify the admitted pair through one retained artifact dirfd."""

    current = _verify_frozen_geometry_at(
        verified.raw_geometry_path,
        verified.metadata_path,
        directory_descriptor,
    )
    if current != verified:
        raise SignatureVerificationError(message)


def verify_frozen_geometry(
    raw_geometry_path: str | os.PathLike[str],
    metadata_path: str | os.PathLike[str],
    *,
    artifact_directory_descriptor: int | None = None,
) -> VerifiedGeometry:
    """Verify Track 4's exact SHA-256 and byte-count binding."""

    raw_path = _absolute_builtin_path(raw_geometry_path, label="geometry input path")
    meta_path = _absolute_builtin_path(metadata_path, label="metadata input path")
    descriptor, _ = _acquire_artifact_directory_descriptor(
        raw_path,
        meta_path,
        artifact_directory_descriptor,
    )
    try:
        return _verify_frozen_geometry_at(raw_path, meta_path, descriptor)
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def load_verified_geometry(
    raw_geometry_path: str | os.PathLike[str],
    metadata_path: str | os.PathLike[str],
    loader: Callable[[Path], Any],
    *,
    artifact_directory_descriptor: int | None = None,
) -> tuple[VerifiedGeometry, Any]:
    """Admit exact bytes before loading, then prove they stayed stable."""

    if not callable(loader):
        raise TypeError("geometry loader must be callable")
    raw_path = _absolute_builtin_path(raw_geometry_path, label="geometry input path")
    meta_path = _absolute_builtin_path(metadata_path, label="metadata input path")
    descriptor, _ = _acquire_artifact_directory_descriptor(
        raw_path,
        meta_path,
        artifact_directory_descriptor,
    )
    try:
        verified = _verify_frozen_geometry_at(raw_path, meta_path, descriptor)
        copied_sha256, copied_size, copied_bytes = _read_regular_file(
            raw_path,
            label=RAW_GEOMETRY_FILENAME,
            maximum_bytes=MAX_GEOMETRY_BYTES,
            include_bytes=True,
            directory_descriptor=descriptor,
            required_mode=0o444,
        )
        if (
            copied_sha256 != verified.geometry_sha256
            or copied_size != verified.geometry_size_bytes
        ):
            raise SignatureVerificationError(
                "raw geometry changed before private verifier staging"
            )
        assert copied_bytes is not None
        with tempfile.TemporaryDirectory(
            prefix="lattice-verifier-geometry-"
        ) as temporary:
            staged_path = Path(temporary) / RAW_GEOMETRY_FILENAME
            try:
                with staged_path.open("xb") as destination:
                    destination.write(copied_bytes)
                    destination.flush()
                    os.fsync(destination.fileno())
                staged_path.chmod(0o400)
                loaded = loader(staged_path)
            except Exception as exc:
                raise GeometryLoadError("verified STEP could not be imported") from exc
            if loaded is None:
                raise GeometryLoadError("verified STEP importer returned no geometry")
            try:
                staged_sha256, staged_size, _ = _read_regular_file(
                    staged_path,
                    label="private staged raw_geometry.step",
                    maximum_bytes=MAX_GEOMETRY_BYTES,
                    include_bytes=False,
                    required_mode=0o400,
                )
            except ValidationAuditError as exc:
                raise SignatureVerificationError(
                    "private verifier STEP changed during independent import"
                ) from exc
            if (
                staged_sha256 != verified.geometry_sha256
                or staged_size != verified.geometry_size_bytes
            ):
                raise SignatureVerificationError(
                    "private verifier STEP changed during independent import"
                )
        after = _verify_frozen_geometry_at(raw_path, meta_path, descriptor)
        if after != verified:
            raise SignatureVerificationError(
                "verification inputs changed during independent geometry import"
            )
        return verified, loaded
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def _utf8_size(value: str) -> int:
    try:
        return len(value.encode("utf-8"))
    except UnicodeError as exc:
        raise ValidationReportError(
            "validation evidence contains invalid Unicode"
        ) from exc


def _bounded_mapping_items(value: Mapping[Any, Any]) -> list[tuple[Any, Any]]:
    """Copy at most one bounded mapping container without calling ``items``."""

    try:
        declared_size = len(value)
    except Exception as exc:
        raise ValidationReportError(
            "validation evidence contains an unreadable object"
        ) from exc
    if declared_size > MAX_EVIDENCE_CONTAINER_ITEMS:
        raise ValidationReportError(
            "validation evidence exceeds the per-container item limit"
        )

    items: list[tuple[Any, Any]] = []
    seen_keys: set[str] = set()
    try:
        for key in value:
            if len(items) >= MAX_EVIDENCE_CONTAINER_ITEMS:
                raise ValidationReportError(
                    "validation evidence exceeds the per-container item limit"
                )
            if type(key) is not str:
                raise ValidationReportError(
                    "validation evidence object keys must be strings"
                )
            if key in seen_keys:
                raise ValidationReportError(
                    "validation evidence contains an inconsistent object"
                )
            seen_keys.add(key)
            items.append((key, value[key]))
    except ValidationReportError:
        raise
    except Exception as exc:
        raise ValidationReportError(
            "validation evidence contains an unreadable object"
        ) from exc
    if len(items) != declared_size:
        raise ValidationReportError(
            "validation evidence contains an inconsistent object"
        )
    return items


def _bounded_mapping_copy(value: Mapping[Any, Any]) -> dict[Any, Any]:
    items = _bounded_mapping_items(value)
    try:
        copied = dict(items)
    except Exception as exc:
        raise ValidationReportError(
            "validation evidence contains an unreadable object"
        ) from exc
    if len(copied) != len(items):
        raise ValidationReportError(
            "validation evidence contains an inconsistent object"
        )
    return copied


def _bounded_json_evidence(value: Any) -> None:
    """Reject evidence that is unsafe or unreasonable to canonicalize."""

    nodes = 0
    string_bytes = 0
    active_containers: set[int] = set()
    stack: list[tuple[Any, int, bool]] = [(value, 0, False)]
    while stack:
        current, depth, exiting = stack.pop()
        if exiting:
            active_containers.remove(id(current))
            continue
        nodes += 1
        if nodes > MAX_EVIDENCE_NODES:
            raise ValidationReportError(
                "validation evidence exceeds the node limit"
            )
        if depth > MAX_EVIDENCE_DEPTH:
            raise ValidationReportError(
                "validation evidence exceeds the nesting depth limit"
            )
        if current is None or isinstance(current, bool):
            continue
        if type(current) is int:
            if abs(current) > MAX_EVIDENCE_ABSOLUTE_NUMBER:
                raise ValidationReportError(
                    "validation evidence contains an unreasonable integer"
                )
            continue
        if type(current) is float:
            if (
                not math.isfinite(current)
                or abs(current) > MAX_EVIDENCE_ABSOLUTE_NUMBER
            ):
                raise ValidationReportError(
                    "validation evidence contains an unreasonable number"
                )
            continue
        if type(current) is str:
            string_bytes += _utf8_size(current)
            if string_bytes > MAX_EVIDENCE_STRING_BYTES:
                raise ValidationReportError(
                    "validation evidence exceeds the string byte limit"
                )
            continue
        if isinstance(current, Mapping):
            identity = id(current)
            if identity in active_containers:
                raise ValidationReportError("validation evidence contains a cycle")
            active_containers.add(identity)
            stack.append((current, depth, True))
            items = _bounded_mapping_items(current)
            for key, child in reversed(items):
                if type(key) is not str:
                    raise ValidationReportError(
                        "validation evidence object keys must be strings"
                    )
                nodes += 1
                if nodes > MAX_EVIDENCE_NODES:
                    raise ValidationReportError(
                        "validation evidence exceeds the node limit"
                    )
                string_bytes += _utf8_size(key)
                if string_bytes > MAX_EVIDENCE_STRING_BYTES:
                    raise ValidationReportError(
                        "validation evidence exceeds the string byte limit"
                    )
                stack.append((child, depth + 1, False))
            continue
        if type(current) in (list, tuple):
            if len(current) > MAX_EVIDENCE_CONTAINER_ITEMS:
                raise ValidationReportError(
                    "validation evidence exceeds the per-container item limit"
                )
            identity = id(current)
            if identity in active_containers:
                raise ValidationReportError("validation evidence contains a cycle")
            active_containers.add(identity)
            stack.append((current, depth, True))
            stack.extend(
                (child, depth + 1, False) for child in reversed(current)
            )
            continue
        raise ValidationReportError(
            "validation evidence contains a non-JSON value"
        )


def _canonical_json_bytes(value: Any) -> bytes:
    _bounded_json_evidence(value)
    try:
        encoded = (
            json.dumps(
                value,
                allow_nan=False,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8")
    except (OverflowError, RecursionError, RuntimeError, TypeError, ValueError) as exc:
        raise ValidationReportError("validation evidence is not canonical JSON") from exc
    if len(encoded) > MAX_REPORT_BYTES:
        raise ValidationReportError("validation evidence exceeds the report byte limit")
    return encoded


def _open_directory_descriptor(
    path: Path,
    *,
    error_type: type[ValidationAuditError],
    label: str,
) -> int:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_DIRECTORY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor: int | None = None
    try:
        descriptor = os.open(path, flags)
        opened = os.fstat(descriptor)
        named = os.stat(path, follow_symlinks=False)
    except OSError as exc:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        raise error_type(f"{label} is unavailable") from exc
    if (
        not stat.S_ISDIR(opened.st_mode)
        or (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino)
    ):
        os.close(descriptor)
        raise error_type(f"{label} changed while it was opened")
    return descriptor


def _require_directory_descriptor_identity(
    path: Path,
    directory_descriptor: int,
    *,
    error_type: type[ValidationAuditError],
    label: str,
) -> None:
    try:
        opened = os.fstat(directory_descriptor)
        named = os.stat(path, follow_symlinks=False)
    except OSError as exc:
        raise error_type(f"{label} changed during publication") from exc
    if (
        not stat.S_ISDIR(opened.st_mode)
        or not stat.S_ISDIR(named.st_mode)
        or (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino)
    ):
        raise error_type(f"{label} changed during publication")


def _require_output_outside_artifact_directory(
    directory_descriptor: int,
    artifact_directory_identity: tuple[int, int],
) -> None:
    """Reject an output directory rooted in the admitted artifact inode."""

    if (
        type(artifact_directory_identity) is not tuple
        or len(artifact_directory_identity) != 2
        or any(
            type(component) is not int or component < 0
            for component in artifact_directory_identity
        )
    ):
        raise ValidationReportError(
            "verified artifact directory identity is malformed"
        )

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_DIRECTORY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    current_descriptor: int | None = None
    next_descriptor: int | None = None
    visited: set[tuple[int, int]] = set()
    try:
        current_descriptor = os.dup(directory_descriptor)
        os.set_inheritable(current_descriptor, False)
        for _ in range(_MAX_DIRECTORY_ANCESTRY_DEPTH):
            current = os.fstat(current_descriptor)
            if not stat.S_ISDIR(current.st_mode):
                raise OSError("output ancestor is not a directory")
            current_identity = current.st_dev, current.st_ino
            if current_identity == artifact_directory_identity:
                raise ValidationReportError(
                    "validation output directory must remain outside the frozen "
                    "artifact directory"
                )
            if current_identity in visited:
                raise ValidationReportError(
                    "validation output directory ancestry contains a cycle"
                )
            visited.add(current_identity)

            next_descriptor = os.open("..", flags, dir_fd=current_descriptor)
            parent = os.fstat(next_descriptor)
            if not stat.S_ISDIR(parent.st_mode):
                raise OSError("output parent is not a directory")
            parent_identity = parent.st_dev, parent.st_ino
            if parent_identity == current_identity:
                return

            previous_descriptor = current_descriptor
            current_descriptor = next_descriptor
            next_descriptor = None
            os.close(previous_descriptor)
        raise ValidationReportError(
            "validation output directory ancestry exceeds its depth limit"
        )
    except ValidationReportError:
        raise
    except OSError as exc:
        raise ValidationReportError(
            "validation output directory ancestry cannot be securely checked"
        ) from exc
    finally:
        if next_descriptor is not None:
            try:
                os.close(next_descriptor)
            except OSError:
                pass
        if current_descriptor is not None:
            try:
                os.close(current_descriptor)
            except OSError:
                pass


def _certify_installed_report(
    directory_descriptor: int,
    target_name: str,
    identity: tuple[int, int],
    *,
    expected_sha256: str,
    expected_size: int,
    mode: int,
) -> None:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    descriptor: int | None = None
    try:
        descriptor = os.open(target_name, flags, dir_fd=directory_descriptor)
        before = os.fstat(descriptor)
        named_before = os.stat(
            target_name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
        if (
            not stat.S_ISREG(before.st_mode)
            or (before.st_dev, before.st_ino) != identity
            or (named_before.st_dev, named_before.st_ino) != identity
            or (hasattr(os, "geteuid") and before.st_uid != os.geteuid())
            or before.st_nlink != 1
            or before.st_size != expected_size
            or stat.S_IMODE(before.st_mode) != mode
        ):
            raise ValidationReportError(
                "validation report identity changed during publication"
            )
        digest = hashlib.sha256()
        size = 0
        while chunk := os.read(descriptor, _CHUNK_SIZE):
            size += len(chunk)
            if size > expected_size:
                raise ValidationReportError(
                    "validation report size changed during publication"
                )
            digest.update(chunk)
        after = os.fstat(descriptor)
        named_after = os.stat(
            target_name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
        before_state = (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
            before.st_mode,
            before.st_nlink,
        )
        after_state = (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
            after.st_mode,
            after.st_nlink,
        )
        if (
            size != expected_size
            or digest.hexdigest() != expected_sha256
            or after_state != before_state
            or (named_after.st_dev, named_after.st_ino) != identity
        ):
            raise ValidationReportError(
                "validation report content changed during publication"
            )
    except ValidationReportError:
        raise
    except OSError as exc:
        raise ValidationReportError(
            "validation report is unavailable during publication"
        ) from exc
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass


def _matching_preexisting_report(
    directory_descriptor: int,
    target_name: str,
    content: bytes,
    *,
    mode: int,
) -> tuple[int, int] | None:
    try:
        named = os.stat(
            target_name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
    except FileNotFoundError:
        return None
    identity = named.st_dev, named.st_ino
    try:
        _certify_installed_report(
            directory_descriptor,
            target_name,
            identity,
            expected_sha256=hashlib.sha256(content).hexdigest(),
            expected_size=len(content),
            mode=mode,
        )
    except ValidationReportError as exc:
        raise ValidationReportError(
            "validation report must not pre-exist with different content"
        ) from exc
    return identity


def _atomic_install(
    path: Path,
    content: bytes,
    *,
    mode: int,
    directory_descriptor: int | None = None,
) -> tuple[int, int]:
    if path.name != VALIDATION_REPORT_FILENAME:
        raise ValidationReportError(
            f"validation report must be named {VALIDATION_REPORT_FILENAME}"
        )
    owns_directory_descriptor = directory_descriptor is None
    if directory_descriptor is None:
        parent = path.parent
        if parent.is_symlink():
            raise ValidationReportError(
                "validation report directory must not be a symlink"
            )
        try:
            parent = parent.resolve(strict=True)
        except OSError as exc:
            raise ValidationReportError(
                "validation report directory is unavailable"
            ) from exc
        if not parent.is_dir():
            raise ValidationReportError(
                "validation report parent must be a directory"
            )
        directory_descriptor = _open_directory_descriptor(
            parent,
            error_type=ValidationReportError,
            label="validation report directory",
        )
    else:
        try:
            if not stat.S_ISDIR(os.fstat(directory_descriptor).st_mode):
                raise OSError("output descriptor is not a directory")
        except OSError as exc:
            raise ValidationReportError(
                "validation report directory descriptor is unavailable"
            ) from exc
    assert directory_descriptor is not None
    target_name = path.name
    temporary_name = f".{path.name}.{secrets.token_hex(16)}.tmp"
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor: int | None = None
    temporary_created = False
    target_linked = False
    target_identity: tuple[int, int] | None = None
    try:
        descriptor = os.open(
            temporary_name,
            flags,
            0o600,
            dir_fd=directory_descriptor,
        )
        temporary_created = True
        view = memoryview(content)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise OSError("short write while creating validation report")
            view = view[written:]
        os.fchmod(descriptor, mode)
        os.fsync(descriptor)
        prepared = os.fstat(descriptor)
        if (
            not stat.S_ISREG(prepared.st_mode)
            or prepared.st_nlink != 1
            or prepared.st_size != len(content)
            or stat.S_IMODE(prepared.st_mode) != mode
        ):
            raise OSError("validation report temporary inode changed")
        target_identity = prepared.st_dev, prepared.st_ino
        try:
            os.link(
                temporary_name,
                target_name,
                src_dir_fd=directory_descriptor,
                dst_dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
        except FileExistsError as exc:
            raise ValidationReportError(
                "validation report must not pre-exist"
            ) from exc
        target_linked = True
        staged = os.stat(
            temporary_name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
        installed = os.stat(
            target_name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
        if (
            not stat.S_ISREG(installed.st_mode)
            or (staged.st_dev, staged.st_ino) != target_identity
            or (installed.st_dev, installed.st_ino) != target_identity
            or installed.st_size != len(content)
            or stat.S_IMODE(installed.st_mode) != mode
        ):
            raise OSError("validation report link identity changed")
        os.unlink(temporary_name, dir_fd=directory_descriptor)
        temporary_created = False
        installed = os.stat(
            target_name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
        if (
            not stat.S_ISREG(installed.st_mode)
            or (installed.st_dev, installed.st_ino) != target_identity
            or installed.st_nlink != 1
            or stat.S_IMODE(installed.st_mode) != mode
            or installed.st_size != len(content)
        ):
            raise OSError("validation report installation is not private")
        os.fsync(directory_descriptor)
        _certify_installed_report(
            directory_descriptor,
            target_name,
            target_identity,
            expected_sha256=hashlib.sha256(content).hexdigest(),
            expected_size=len(content),
            mode=mode,
        )
        return installed.st_dev, installed.st_ino
    except BaseException as exc:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
            descriptor = None
        rollback_error: OSError | None = None
        if target_linked:
            try:
                named = os.stat(
                    target_name,
                    dir_fd=directory_descriptor,
                    follow_symlinks=False,
                )
                if target_identity is None or (
                    named.st_dev,
                    named.st_ino,
                ) != target_identity:
                    raise OSError("validation report target was substituted")
                os.unlink(target_name, dir_fd=directory_descriptor)
            except FileNotFoundError:
                pass
            except OSError as cleanup_exc:
                rollback_error = cleanup_exc
        if temporary_created:
            try:
                os.unlink(temporary_name, dir_fd=directory_descriptor)
            except FileNotFoundError:
                pass
            except OSError as cleanup_exc:
                rollback_error = rollback_error or cleanup_exc
        try:
            os.fsync(directory_descriptor)
        except OSError as cleanup_exc:
            rollback_error = rollback_error or cleanup_exc
        if rollback_error is not None:
            raise ValidationReportError(
                "cannot roll back failed validation report installation"
            ) from rollback_error
        if isinstance(exc, ValidationReportError):
            raise
        if isinstance(exc, OSError):
            raise ValidationReportError(
                "cannot atomically install validation report"
            ) from exc
        raise
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        if owns_directory_descriptor:
            try:
                os.close(directory_descriptor)
            except OSError:
                pass


def _remove_installed_report(
    path: Path,
    identity: tuple[int, int],
    *,
    directory_descriptor: int | None = None,
) -> None:
    owns_directory_descriptor = directory_descriptor is None
    if directory_descriptor is None:
        try:
            parent = path.parent.resolve(strict=True)
        except OSError as exc:
            raise ValidationReportError(
                "validation report directory is unavailable during rollback"
            ) from exc
        directory_descriptor = _open_directory_descriptor(
            parent,
            error_type=ValidationReportError,
            label="validation report directory",
        )
    assert directory_descriptor is not None
    try:
        try:
            named = os.stat(
                path.name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
        except FileNotFoundError as exc:
            raise ValidationReportError(
                "validation report disappeared before transaction rollback"
            ) from exc
        if (
            not stat.S_ISREG(named.st_mode)
            or (named.st_dev, named.st_ino) != identity
        ):
            raise ValidationReportError(
                "validation report changed before transaction rollback"
            )
        os.unlink(path.name, dir_fd=directory_descriptor)
        os.fsync(directory_descriptor)
    except OSError as exc:
        raise ValidationReportError(
            "cannot roll back validation report transaction"
        ) from exc
    finally:
        if owns_directory_descriptor:
            os.close(directory_descriptor)


def _normal_checks(checks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if type(checks) not in (list, tuple) or not checks:
        raise ValidationReportError("approval requires at least one physical check")
    if len(checks) > MAX_CHECKS:
        raise ValidationReportError("validation check count exceeds its limit")
    normalized: list[dict[str, Any]] = []
    identifiers: set[str] = set()
    for index, check in enumerate(checks):
        if type(check) is not dict:
            raise ValidationReportError(f"check {index} must be an object")
        if any(type(key) is not str for key in dict.keys(check)):
            raise ValidationReportError(f"check {index} keys must be exact strings")
        item = dict(check)
        if set(item) != _CHECK_KEYS:
            raise ValidationReportError(
                f"check {index} has missing or unexpected fields"
            )
        identifier = item.get("id")
        if (
            type(identifier) is not str
            or not identifier
            or len(identifier.encode("utf-8")) > 256
            or identifier in identifiers
        ):
            raise ValidationReportError("checks require unique non-empty IDs")
        identifiers.add(identifier)
        if type(item.get("status")) is not str or item["status"] not in {
            "pass",
            "fail",
        }:
            raise ValidationReportError(f"check {identifier} has an invalid status")
        if type(item.get("severity")) is not str or item["severity"] not in {
            "hard",
            "soft",
        }:
            raise ValidationReportError(f"check {identifier} has an invalid severity")
        if type(item.get("kind")) is not str or item["kind"] not in _CHECK_KINDS:
            raise ValidationReportError(f"check {identifier} has an invalid kind")
        evidence = tuple(
            item.get(field) for field in ("measured", "requirement", "target")
        )
        if any(type(value) is not dict or not value for value in evidence):
            raise ValidationReportError(
                f"check {identifier} requires non-empty measured, requirement, "
                "and target objects"
            )
        if item["kind"] == "validation_error" and item["status"] == "pass":
            raise ValidationReportError("validation_error checks cannot pass")
        coordinate = item.get("fail_coordinate_mm")
        coordinate_is_valid = (
            type(coordinate) in (list, tuple)
            and len(coordinate) == 3
            and all(
                _is_finite_real(value)
                and abs(value) <= 1_000_000.0
                for value in coordinate
            )
        )
        if item["status"] == "pass" and coordinate is not None:
            raise ValidationReportError(
                f"passing check {identifier} must not claim a failure coordinate"
            )
        if (
            item["status"] == "fail"
            and item["kind"] != "validation_error"
            and not coordinate_is_valid
        ):
            raise ValidationReportError(
                f"failed physical check {identifier} requires a finite coordinate"
            )
        normalized.append(item)
    return normalized


def _failure_markers(checks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    markers: list[dict[str, Any]] = []
    for check in checks:
        coordinate = check.get("fail_coordinate_mm")
        if check.get("status") != "fail" or coordinate is None:
            continue
        if (
            type(coordinate) in (list, tuple)
            and len(coordinate) == 3
            and all(
                _is_finite_real(value)
                for value in coordinate
            )
        ):
            markers.append(
                {"check_id": check["id"], "coordinate_mm": list(coordinate)}
            )
    return markers


def _check_summary(checks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by_kind: dict[str, dict[str, int]] = {}
    for check in checks:
        counts = by_kind.setdefault(check["kind"], {"failed": 0, "passed": 0})
        counts["passed" if check["status"] == "pass" else "failed"] += 1
    failed = sum(check["status"] == "fail" for check in checks)
    return {
        "by_kind": {kind: by_kind[kind] for kind in sorted(by_kind)},
        "failed": failed,
        "hard_failed": sum(
            check["status"] == "fail" and check["severity"] == "hard"
            for check in checks
        ),
        "passed": len(checks) - failed,
        "soft_failed": sum(
            check["status"] == "fail" and check["severity"] == "soft"
            for check in checks
        ),
        "total": len(checks),
    }


def _run_config_binding(snapshot: bytes | None) -> dict[str, Any]:
    if snapshot is None:
        snapshot = _DEFAULT_RUN_CONFIG_SNAPSHOT
    if type(snapshot) is not bytes or not 0 < len(snapshot) <= MAX_RUN_CONFIG_BYTES:
        raise ValidationReportError(
            "run config snapshot must be bounded canonical JSON bytes"
        )
    try:
        payload = _standard_json(snapshot, label="run config snapshot")
    except MetadataValidationError as exc:
        raise ValidationReportError("run config snapshot is invalid JSON") from exc
    if (
        not isinstance(payload, dict)
        or set(payload) != _RUN_CONFIG_KEYS
        or not isinstance(payload.get("constraints"), dict)
        or not isinstance(payload.get("hole_probes"), list)
        or not isinstance(payload.get("wall_probes"), list)
    ):
        raise ValidationReportError("run config snapshot has an invalid shape")
    _bounded_json_evidence(payload)
    canonical = json.dumps(
        payload,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    if canonical != snapshot:
        raise ValidationReportError("run config snapshot is not canonical JSON")
    return {
        "canonicalization": _RUN_CONFIG_CANONICALIZATION,
        "sha256": hashlib.sha256(snapshot).hexdigest(),
        "size_bytes": len(snapshot),
    }


def _approved_measurements_are_valid(measurements: Mapping[str, Any]) -> bool:
    volume = measurements.get("volume_mm3")
    center = measurements.get("center_of_mass_mm")
    box = measurements.get("bounding_box_mm")
    if (
        measurements.get("kind") != "verified_step_measurements"
        or measurements.get("length_unit") != "mm"
        or measurements.get("coordinate_convention") != "right-handed-z-up"
        or measurements.get("is_valid") is not True
        or type(measurements.get("solid_count")) is not int
        or measurements["solid_count"] != 1
        or not _is_finite_real(volume)
        or volume <= 0.0
        or type(center) not in (list, tuple)
        or len(center) != 3
        or any(
            not _is_finite_real(value)
            or abs(value) > 1_000_000.0
            for value in center
        )
        or type(box) is not dict
        or any(type(key) is not str for key in box)
        or set(box) != _BOUNDING_BOX_KEYS
    ):
        return False
    if any(
        not _is_finite_real(box[key])
        or abs(box[key]) > (2_000_000.0 if key.endswith("_size") else 1_000_000.0)
        for key in _BOUNDING_BOX_KEYS
    ):
        return False
    for coordinate_index, axis in enumerate("xyz"):
        minimum = float(box[f"{axis}_min"])
        maximum = float(box[f"{axis}_max"])
        size = float(box[f"{axis}_size"])
        if minimum >= maximum or size <= 0.0 or not math.isclose(
            size, maximum - minimum, rel_tol=1e-9, abs_tol=1e-7
        ):
            return False
        coordinate = float(center[coordinate_index])
        tolerance = max(1e-7, size * 1e-9)
        if coordinate < minimum - tolerance or coordinate > maximum + tolerance:
            return False
    box_volume = (
        float(box["x_size"])
        * float(box["y_size"])
        * float(box["z_size"])
    )
    if volume > box_volume + max(1e-7, box_volume * 1e-9):
        return False
    return True


def _ledger_lines(raw: bytes) -> Iterator[tuple[int, str, bytes]]:
    """Yield bounded UTF-8 ledger records without materializing all lines."""

    if not raw:
        return
    if not raw.endswith(b"\n"):
        raise ValidationLedgerError("validation ledger has a partial final record")
    start = 0
    line_number = 0
    while start < len(raw):
        end = raw.find(b"\n", start)
        if end < 0:  # Defensive: the final-newline check above makes this unreachable.
            raise ValidationLedgerError(
                "validation ledger has a partial final record"
            )
        line_number += 1
        encoded = raw[start:end]
        if len(encoded) > MAX_LEDGER_RECORD_BYTES:
            raise ValidationLedgerError(
                f"validation ledger record {line_number} exceeds its byte limit"
            )
        try:
            line = encoded.decode("utf-8")
        except UnicodeError as exc:
            raise ValidationLedgerError("validation ledger is not UTF-8") from exc
        yield line_number, line, encoded
        start = end + 1


def _ledger_previous_hash(raw: bytes) -> str:
    if not raw:
        return _ZERO_SHA256
    previous = _ZERO_SHA256
    seen_approvals: set[tuple[Any, ...]] = set()
    for line_number, line, encoded in _ledger_lines(raw):
        try:
            record = json.loads(
                line,
                object_pairs_hook=_unique_object,
                parse_constant=lambda token: (_ for _ in ()).throw(
                    ValueError(token)
                ),
            )
        except (ValueError, RecursionError) as exc:
            raise ValidationLedgerError(
                f"validation ledger record {line_number} is invalid JSON"
            ) from exc
        if not isinstance(record, dict) or set(record) != _LEDGER_RECORD_KEYS:
            raise ValidationLedgerError(
                f"validation ledger record {line_number} has an invalid shape"
            )
        if _canonical_json_bytes(record) != encoded + b"\n":
            raise ValidationLedgerError(
                f"validation ledger record {line_number} is not canonical JSON"
            )
        claimed = record.pop("record_sha256")
        if not _is_sha256(claimed) or record.get("previous_record_sha256") != previous:
            raise ValidationLedgerError(
                f"validation ledger chain breaks at record {line_number}"
            )
        if (
            type(record.get("schema_version")) is not int
            or record["schema_version"] != 1
            or record.get("decision") != "approved"
            or not _is_sha256(record.get("geometry_sha256"))
            or not _is_sha256(record.get("metadata_sha256"))
            or not _is_sha256(record.get("report_sha256"))
        ):
            raise ValidationLedgerError(
                f"validation ledger record {line_number} has invalid values"
            )
        expected = hashlib.sha256(_canonical_json_bytes(record)).hexdigest()
        if claimed != expected:
            raise ValidationLedgerError(
                f"validation ledger record {line_number} has an invalid signature"
            )
        approval = tuple(record[key] for key in sorted(_LEDGER_APPEND_KEYS))
        if approval in seen_approvals:
            raise ValidationLedgerError(
                f"validation ledger record {line_number} duplicates an approval"
            )
        seen_approvals.add(approval)
        previous = claimed
    return previous


def _validated_ledger_append_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    try:
        normalized = _bounded_mapping_copy(payload)
    except ValidationReportError as exc:
        raise ValidationLedgerError(
            "internal validation ledger payload is malformed"
        ) from exc
    if set(normalized) != _LEDGER_APPEND_KEYS:
        raise ValidationLedgerError("internal validation ledger payload is malformed")
    if (
        normalized.get("decision") != "approved"
        or type(normalized.get("schema_version")) is not int
        or normalized["schema_version"] != 1
        or not _is_sha256(normalized.get("geometry_sha256"))
        or not _is_sha256(normalized.get("metadata_sha256"))
        or not _is_sha256(normalized.get("report_sha256"))
    ):
        raise ValidationLedgerError("internal validation ledger payload has invalid values")
    return normalized


def _ledger_record(
    normalized_payload: Mapping[str, Any], previous: str
) -> dict[str, Any]:
    record_payload = {
        **normalized_payload,
        "previous_record_sha256": previous,
    }
    if set(record_payload) != _LEDGER_PAYLOAD_KEYS:
        raise ValidationLedgerError("internal validation ledger payload is malformed")
    return {
        **record_payload,
        "record_sha256": hashlib.sha256(
            _canonical_json_bytes(record_payload)
        ).hexdigest(),
    }


def _matching_ledger_record(
    raw: bytes, normalized_payload: Mapping[str, Any]
) -> dict[str, Any] | None:
    if not raw:
        return None
    for _line_number, line, _encoded in _ledger_lines(raw):
        record = json.loads(line)
        if all(record.get(key) == value for key, value in normalized_payload.items()):
            return record
    return None


def _ledger_state(file_stat: os.stat_result) -> tuple[int, ...]:
    return (
        file_stat.st_dev,
        file_stat.st_ino,
        file_stat.st_size,
        file_stat.st_mtime_ns,
        file_stat.st_ctime_ns,
        file_stat.st_mode,
        file_stat.st_uid,
        file_stat.st_nlink,
    )


def _secure_ledger_stat(file_stat: os.stat_result) -> bool:
    owner_matches = not hasattr(os, "geteuid") or file_stat.st_uid == os.geteuid()
    mode = stat.S_IMODE(file_stat.st_mode)
    return (
        stat.S_ISREG(file_stat.st_mode)
        and owner_matches
        and file_stat.st_nlink == 1
        and mode == 0o600
        and file_stat.st_size <= MAX_LEDGER_BYTES
    )


def _remove_created_empty_ledger(
    directory_descriptor: int,
    target_name: str,
    descriptor: int,
) -> None:
    current = os.fstat(descriptor)
    if not stat.S_ISREG(current.st_mode) or current.st_size != 0:
        raise OSError("new validation ledger is not empty")
    try:
        named = os.stat(
            target_name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
    except FileNotFoundError:
        return
    if (current.st_dev, current.st_ino) != (named.st_dev, named.st_ino):
        raise OSError("new validation ledger path was substituted")
    os.unlink(target_name, dir_fd=directory_descriptor)
    os.fsync(directory_descriptor)


def _append_ledger(
    path: Path,
    payload: dict[str, Any],
    *,
    directory_descriptor: int | None = None,
) -> dict[str, Any]:
    if path.name != VALIDATION_LEDGER_FILENAME:
        raise ValidationLedgerError(
            f"validation ledger must be named {VALIDATION_LEDGER_FILENAME}"
        )
    normalized_payload = _validated_ledger_append_payload(payload)
    owns_directory_descriptor = directory_descriptor is None
    if directory_descriptor is None:
        if path.parent.is_symlink():
            raise ValidationLedgerError(
                "validation ledger directory must not be a symlink"
            )
        try:
            parent = path.parent.resolve(strict=True)
        except OSError as exc:
            raise ValidationLedgerError(
                "validation ledger directory is unavailable"
            ) from exc
        if not parent.is_dir():
            raise ValidationLedgerError(
                "validation ledger parent must be a directory"
            )
        directory_descriptor = _open_directory_descriptor(
            parent,
            error_type=ValidationLedgerError,
            label="validation ledger directory",
        )
    else:
        try:
            if not stat.S_ISDIR(os.fstat(directory_descriptor).st_mode):
                raise OSError("output descriptor is not a directory")
        except OSError as exc:
            raise ValidationLedgerError(
                "validation ledger directory descriptor is unavailable"
            ) from exc
    assert directory_descriptor is not None
    target_name = path.name
    flags = os.O_RDWR | os.O_APPEND | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    descriptor: int | None = None
    created = False
    try:
        try:
            descriptor = os.open(
                target_name,
                flags,
                dir_fd=directory_descriptor,
            )
        except FileNotFoundError:
            try:
                descriptor = os.open(
                    target_name,
                    flags | os.O_CREAT | os.O_EXCL,
                    0o600,
                    dir_fd=directory_descriptor,
                )
                created = True
            except FileExistsError:
                descriptor = os.open(
                    target_name,
                    flags,
                    dir_fd=directory_descriptor,
                )
        assert descriptor is not None
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        before = os.fstat(descriptor)
        if not _secure_ledger_stat(before):
            raise ValidationLedgerError(
                "validation ledger is not a private bounded regular file"
            )
        named_before = os.stat(
            target_name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
        if (before.st_dev, before.st_ino) != (
            named_before.st_dev,
            named_before.st_ino,
        ):
            raise ValidationLedgerError(
                "validation ledger path changed while it was opened"
            )
        os.fsync(directory_descriptor)
        os.lseek(descriptor, 0, os.SEEK_SET)
        remaining = before.st_size
        chunks: list[bytes] = []
        while remaining:
            chunk = os.read(descriptor, min(_CHUNK_SIZE, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after_read = os.fstat(descriptor)
        if len(raw) != before.st_size or _ledger_state(after_read) != _ledger_state(
            before
        ):
            raise ValidationLedgerError("validation ledger changed while being read")
        if raw and not raw.endswith(b"\n"):
            final_newline = raw.rfind(b"\n")
            prefix = raw[: final_newline + 1] if final_newline >= 0 else b""
            partial = raw[final_newline + 1 :]
            prefix_previous = _ledger_previous_hash(prefix)
            expected_line = _canonical_json_bytes(
                _ledger_record(normalized_payload, prefix_previous)
            )
            if not partial or not expected_line.startswith(partial):
                _ledger_previous_hash(raw)
                raise ValidationLedgerError(
                    "validation ledger has an unrecoverable partial record"
                )
            os.ftruncate(descriptor, len(prefix))
            os.fsync(descriptor)
            os.fsync(directory_descriptor)
            recovered = os.fstat(descriptor)
            recovered_named = os.stat(
                target_name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
            if (
                not _secure_ledger_stat(recovered)
                or recovered.st_size != len(prefix)
                or (recovered.st_dev, recovered.st_ino)
                != (before.st_dev, before.st_ino)
                or (recovered_named.st_dev, recovered_named.st_ino)
                != (before.st_dev, before.st_ino)
            ):
                raise _IndeterminateLedgerError(
                    "validation ledger partial-record recovery is indeterminate"
                )
            before = recovered
            raw = prefix
        previous = _ledger_previous_hash(raw)
        current = os.fstat(descriptor)
        named_current = os.stat(
            target_name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
        if (
            _ledger_state(current) != _ledger_state(before)
            or (current.st_dev, current.st_ino)
            != (named_current.st_dev, named_current.st_ino)
        ):
            raise ValidationLedgerError(
                "validation ledger changed before approval append"
            )
        existing_record = _matching_ledger_record(raw, normalized_payload)
        if existing_record is not None:
            return existing_record
        record = _ledger_record(normalized_payload, previous)
        line = _canonical_json_bytes(record)
        if before.st_size + len(line) > MAX_LEDGER_BYTES:
            raise ValidationLedgerError("validation ledger exceeds its byte limit")
        appended_bytes = 0
        committed = False
        try:
            appended_bytes = os.write(descriptor, line)
            if appended_bytes != len(line):
                raise OSError("short write while appending validation ledger")
            after_write = os.fstat(descriptor)
            named_after_write = os.stat(
                target_name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
            if (
                (after_write.st_dev, after_write.st_ino)
                != (before.st_dev, before.st_ino)
                or after_write.st_size != before.st_size + len(line)
                or after_write.st_nlink != 1
                or (named_after_write.st_dev, named_after_write.st_ino)
                != (before.st_dev, before.st_ino)
            ):
                raise OSError("validation ledger append identity changed")
            os.fsync(descriptor)
            after_sync = os.fstat(descriptor)
            named_after_sync = os.stat(
                target_name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
            if (
                not _secure_ledger_stat(after_sync)
                or after_sync.st_size != before.st_size + len(line)
                or (after_sync.st_dev, after_sync.st_ino)
                != (before.st_dev, before.st_ino)
                or (named_after_sync.st_dev, named_after_sync.st_ino)
                != (before.st_dev, before.st_ino)
            ):
                raise OSError("validation ledger identity changed during fsync")
            os.fsync(directory_descriptor)
            final = os.fstat(descriptor)
            named_final = os.stat(
                target_name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
            if (
                not _secure_ledger_stat(final)
                or final.st_size != before.st_size + len(line)
                or (final.st_dev, final.st_ino) != (before.st_dev, before.st_ino)
                or (named_final.st_dev, named_final.st_ino)
                != (before.st_dev, before.st_ino)
            ):
                raise OSError(
                    "validation ledger identity changed after durable append"
                )
            committed = True
            return record
        except BaseException as exc:
            if appended_bytes and not committed:
                try:
                    rollback_stat = os.fstat(descriptor)
                    rollback_named = os.stat(
                        target_name,
                        dir_fd=directory_descriptor,
                        follow_symlinks=False,
                    )
                    if (
                        (rollback_stat.st_dev, rollback_stat.st_ino)
                        != (before.st_dev, before.st_ino)
                        or rollback_stat.st_size != before.st_size + appended_bytes
                        or (rollback_named.st_dev, rollback_named.st_ino)
                        != (before.st_dev, before.st_ino)
                    ):
                        raise OSError("ledger rollback identity is uncertain")
                    os.ftruncate(descriptor, before.st_size)
                    os.fsync(descriptor)
                    rolled_back = os.fstat(descriptor)
                    if rolled_back.st_size != before.st_size:
                        raise OSError("ledger rollback did not restore original size")
                except OSError as rollback_exc:
                    raise _IndeterminateLedgerError(
                        "validation ledger append outcome is indeterminate"
                    ) from rollback_exc
            if isinstance(exc, ValidationLedgerError):
                raise
            if isinstance(exc, OSError):
                raise ValidationLedgerError("cannot append validation ledger") from exc
            raise
    except _IndeterminateLedgerError:
        raise
    except BaseException as exc:
        if created and descriptor is not None:
            try:
                _remove_created_empty_ledger(
                    directory_descriptor,
                    target_name,
                    descriptor,
                )
            except OSError as cleanup_exc:
                raise ValidationLedgerError(
                    "cannot clean failed new validation ledger"
                ) from cleanup_exc
        if isinstance(exc, ValidationLedgerError):
            raise
        if isinstance(exc, OSError):
            raise ValidationLedgerError(
                "cannot securely append validation ledger"
            ) from exc
        raise
    finally:
        if descriptor is not None:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(descriptor)
            except OSError:
                pass
        if owns_directory_descriptor:
            try:
                os.close(directory_descriptor)
            except OSError:
                pass


def write_validation_outcome(
    verified: VerifiedGeometry,
    *,
    checks: Sequence[Mapping[str, Any]],
    approved: bool,
    report_path: str | os.PathLike[str],
    ledger_path: str | os.PathLike[str],
    measurements: Mapping[str, Any] | None = None,
    run_config_snapshot: bytes | None = None,
    expected_output_directory_identity: tuple[int, int] | None = None,
    artifact_directory_descriptor: int | None = None,
) -> dict[str, Any]:
    """Write one immutable report and ledger-link only a real approval."""

    verified = _require_exact_verified_geometry(verified)
    report_target = _builtin_path(
        report_path,
        label="validation report path",
        error_type=ValidationReportError,
    )
    ledger_target = _builtin_path(
        ledger_path,
        label="validation ledger path",
        error_type=ValidationLedgerError,
    )
    if not isinstance(approved, bool):
        raise ValidationReportError("approved must be boolean")
    normalized_checks = _normal_checks(checks)
    hard_checks = [item for item in normalized_checks if item["severity"] == "hard"]
    if not hard_checks:
        raise ValidationReportError("approval decision requires at least one hard check")
    expected_approval = all(item["status"] == "pass" for item in normalized_checks)
    if approved != expected_approval:
        raise ValidationReportError(
            "approval decision conflicts with physical check results"
        )
    if measurements is None:
        normalized_measurements: dict[str, Any] = {}
    elif isinstance(measurements, Mapping):
        normalized_measurements = _bounded_mapping_copy(measurements)
    else:
        raise ValidationReportError("measurements must be an object")
    if approved and not _approved_measurements_are_valid(normalized_measurements):
        raise ValidationReportError(
            "approval requires one valid positive-volume measured solid"
        )

    artifact_descriptor, artifact_identity = (
        _acquire_artifact_directory_descriptor(
            verified.raw_geometry_path,
            verified.metadata_path,
            artifact_directory_descriptor,
        )
    )
    try:
        if artifact_identity != verified.artifact_directory_identity:
            raise SignatureVerificationError(
                "verification artifact directory changed before decision publication"
            )
        current = _verify_frozen_geometry_at(
            verified.raw_geometry_path,
            verified.metadata_path,
            artifact_descriptor,
        )
    finally:
        try:
            os.close(artifact_descriptor)
        except OSError:
            pass
    if current != verified:
        raise SignatureVerificationError(
            "verification inputs changed before decision publication"
        )

    signature_links = verified.signature_links()
    signature_links["run_config"] = _run_config_binding(run_config_snapshot)
    report = {
        "approved": approved,
        "checks": normalized_checks,
        "decision": "approved" if approved else "rejected",
        "measurements": normalized_measurements,
        "report_schema_version": 1,
        "signature_links": signature_links,
        "visualization": {
            "bounding_box_mm": normalized_measurements.get("bounding_box_mm"),
            "check_summary": _check_summary(normalized_checks),
            "failure_markers": _failure_markers(normalized_checks),
        },
    }
    report_bytes = _canonical_json_bytes(report)
    canonical_report = json.loads(report_bytes)
    if report_target.name != VALIDATION_REPORT_FILENAME:
        raise ValidationReportError(
            f"validation report must be named {VALIDATION_REPORT_FILENAME}"
        )
    if ledger_target.name != VALIDATION_LEDGER_FILENAME:
        raise ValidationLedgerError(
            f"validation ledger must be named {VALIDATION_LEDGER_FILENAME}"
        )
    try:
        report_parent = report_target.parent.resolve(strict=True)
        ledger_parent = ledger_target.parent.resolve(strict=True)
    except OSError as exc:
        raise ValidationReportError("validation output directory is unavailable") from exc
    report_target = report_parent / report_target.name
    ledger_target = ledger_parent / ledger_target.name
    try:
        report_parent.relative_to(verified.raw_geometry_path.parent)
        report_inside_artifacts = True
    except ValueError:
        report_inside_artifacts = False
    if report_inside_artifacts:
        raise ValidationReportError(
            "validation report must not be written into the frozen artifact directory"
        )
    if ledger_parent != report_parent:
        raise ValidationLedgerError(
            "validation report and ledger must share one writable output directory"
        )
    report_sha256 = hashlib.sha256(report_bytes).hexdigest()
    directory_descriptor = _open_directory_descriptor(
        report_parent,
        error_type=ValidationReportError,
        label="validation output directory",
    )
    try:
        transaction_artifact_descriptor, transaction_artifact_identity = (
            _acquire_artifact_directory_descriptor(
                verified.raw_geometry_path,
                verified.metadata_path,
                artifact_directory_descriptor,
            )
        )
    except BaseException:
        try:
            os.close(directory_descriptor)
        except OSError:
            pass
        raise
    report_identity: tuple[int, int] | None = None
    report_preexisting = False
    try:
        if transaction_artifact_identity != verified.artifact_directory_identity:
            raise SignatureVerificationError(
                "verification artifact directory changed before output publication"
            )
        _require_output_outside_artifact_directory(
            directory_descriptor,
            verified.artifact_directory_identity,
        )
        if expected_output_directory_identity is not None:
            if (
                type(expected_output_directory_identity) is not tuple
                or len(expected_output_directory_identity) != 2
                or any(
                    type(component) is not int or component < 0
                    for component in expected_output_directory_identity
                )
            ):
                raise ValidationReportError(
                    "expected output directory identity is malformed"
                )
            opened_output = os.fstat(directory_descriptor)
            if (opened_output.st_dev, opened_output.st_ino) != (
                expected_output_directory_identity
            ):
                raise ValidationReportError(
                    "validation output directory changed since admission"
                )
        report_identity = _matching_preexisting_report(
            directory_descriptor,
            report_target.name,
            report_bytes,
            mode=0o444,
        )
        _require_verified_geometry_at(
            verified,
            transaction_artifact_descriptor,
            message="verification inputs changed before output publication",
        )
        if report_identity is None:
            report_identity = _atomic_install(
                report_target,
                report_bytes,
                mode=0o444,
                directory_descriptor=directory_descriptor,
            )
        else:
            report_preexisting = True
        try:
            _require_directory_descriptor_identity(
                report_parent,
                directory_descriptor,
                error_type=ValidationReportError,
                label="validation output directory",
            )
            _certify_installed_report(
                directory_descriptor,
                report_target.name,
                report_identity,
                expected_sha256=report_sha256,
                expected_size=len(report_bytes),
                mode=0o444,
            )
            if not approved:
                _require_verified_geometry_at(
                    verified,
                    transaction_artifact_descriptor,
                    message="verification inputs changed during decision publication",
                )
        except BaseException:
            if not report_preexisting:
                _remove_installed_report(
                    report_target,
                    report_identity,
                    directory_descriptor=directory_descriptor,
                )
            raise
        if approved:
            try:
                _require_verified_geometry_at(
                    verified,
                    transaction_artifact_descriptor,
                    message="verification inputs changed before approval publication",
                )
                _append_ledger(
                    ledger_target,
                    {
                        "decision": "approved",
                        "geometry_sha256": verified.geometry_sha256,
                        "metadata_sha256": verified.metadata_sha256,
                        "report_sha256": report_sha256,
                        "schema_version": 1,
                    },
                    directory_descriptor=directory_descriptor,
                )
            except _IndeterminateLedgerError:
                raise
            except BaseException:
                if not report_preexisting:
                    _remove_installed_report(
                        report_target,
                        report_identity,
                        directory_descriptor=directory_descriptor,
                    )
                raise
            try:
                _certify_installed_report(
                    directory_descriptor,
                    report_target.name,
                    report_identity,
                    expected_sha256=report_sha256,
                    expected_size=len(report_bytes),
                    mode=0o444,
                )
                _require_directory_descriptor_identity(
                    report_parent,
                    directory_descriptor,
                    error_type=ValidationReportError,
                    label="validation output directory",
                )
                _require_verified_geometry_at(
                    verified,
                    transaction_artifact_descriptor,
                    message="verification inputs changed during approval publication",
                )
            except BaseException as exc:
                raise _IndeterminateLedgerError(
                    "validation approval publication outcome is indeterminate"
                ) from exc
        return canonical_report
    finally:
        try:
            os.close(directory_descriptor)
        except OSError:
            pass
        try:
            os.close(transaction_artifact_descriptor)
        except OSError:
            pass


__all__ = [
    "COMPILATION_METADATA_FILENAME",
    "GeometryLoadError",
    "MetadataValidationError",
    "RAW_GEOMETRY_FILENAME",
    "SignatureVerificationError",
    "VALIDATION_LEDGER_FILENAME",
    "VALIDATION_REPORT_FILENAME",
    "ValidationAuditError",
    "ValidationLedgerError",
    "ValidationReportError",
    "VerifiedGeometry",
    "load_verified_geometry",
    "verify_frozen_geometry",
]
