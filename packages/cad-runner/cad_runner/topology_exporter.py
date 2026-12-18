"""Validated, hash-bound CadQuery topology export.

The compiler supplies a CadQuery ``Shape`` or ``Workplane`` and an already
created staging directory.  This module validates the geometry before any
filesystem mutation, renders every required representation in a private
directory inside that stage, verifies and hashes the exact bytes, and publishes
``compilation_metadata.json`` last as the bundle's commit marker.

No output owned by another invocation is overwritten.  A failed invocation
removes only directory entries that it created itself.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import stat
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .gltf_verifier import (
    GltfVerificationError,
    _accessors,
    _buffer_views,
    _decode_accessor,
    verify_gltf_mesh,
)
from .runtime_diagnostics import diagnose_cadquery_exception
from .stl_verifier import (
    StlVerificationError,
    verify_stl_body_meshes,
    verify_stl_mesh,
)


_HASH_CHUNK_SIZE = 1024 * 1024
_MAX_FACE_COUNT = 100_000
_MAX_ABS_COORDINATE_MM = 1_000_000.0
_LINEAR_TOLERANCE_SCALE = 1.0e-4
_LINEAR_TOLERANCE_FLOOR_MM = 1.0e-7
_LINEAR_TOLERANCE_POLICY = "bbox_diagonal_relative_v2"
_DEFAULT_ANGULAR_TOLERANCE_RAD = 0.05
_METADATA_FILENAME = "compilation_metadata.json"
_SAFE_STEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_BINARY_STL_HEADER_SIZE = 84
_BINARY_STL_TRIANGLE_SIZE = 50
_BINARY_STL_TRIANGLE = struct.Struct("<12fH")
_MAX_GLTF_JSON_NORMALIZATION_BYTES = 16 * 1024 * 1024
_MAX_GLTF_BUFFER_NORMALIZATION_BYTES = 256 * 1024 * 1024
_GLTF_INDEX_FORMATS = {5121: "B", 5123: "H", 5125: "I"}


class GeometryExportError(RuntimeError):
    """Base class for clean Track 13 export failures."""


class ShapeValidationError(GeometryExportError):
    """The supplied object is not sane, positive-volume CadQuery geometry."""


class ExportWriteError(GeometryExportError):
    """CadQuery or the filesystem could not write a required representation."""


class ExportIntegrityError(GeometryExportError):
    """An output path or serialized artifact failed integrity checks."""


class MetadataWriteError(GeometryExportError):
    """The final compilation metadata commit marker could not be published."""


class MetadataRollbackError(MetadataWriteError):
    """Metadata rollback could not be proven durable; artifacts are preserved."""


class ExportRollbackError(ExportWriteError):
    """Artifact rollback could not be completed without leaving partial output."""


def _safe_errno(exc: BaseException) -> int | None:
    """Read an external errno without trusting arbitrary exception hooks."""

    try:
        error_number = getattr(exc, "errno", None)
    except Exception:
        return None
    if isinstance(error_number, int) and not isinstance(error_number, bool):
        return error_number
    return None


def _safe_exception_kind(exc: BaseException) -> str:
    """Describe an external failure without retaining a path-bearing message."""

    kind = type(exc).__name__
    error_number = _safe_errno(exc)
    if isinstance(error_number, int):
        return f"{kind}(errno={error_number})"
    return kind


def _sanitized_exception_cause(exc: BaseException) -> BaseException:
    """Retain safe exception taxonomy while removing external path details."""

    kind = _safe_exception_kind(exc)
    error_number = _safe_errno(exc)
    if isinstance(exc, FileNotFoundError):
        if isinstance(error_number, int):
            return FileNotFoundError(error_number, kind)
        return FileNotFoundError(kind)
    if isinstance(exc, PermissionError):
        if isinstance(error_number, int):
            return PermissionError(error_number, kind)
        return PermissionError(kind)
    if isinstance(exc, ImportError):
        return ImportError(kind)
    if isinstance(exc, TypeError):
        return TypeError(kind)
    if isinstance(exc, AttributeError):
        return AttributeError(kind)
    if isinstance(exc, ValueError):
        return ValueError(kind)
    if isinstance(exc, OSError):
        if isinstance(error_number, int):
            return OSError(error_number, kind)
        return OSError(kind)
    if isinstance(exc, ShapeValidationError):
        return ShapeValidationError(kind)
    return RuntimeError(kind)


def _positive_finite(value: object, *, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite positive number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be a finite positive number") from exc
    if not math.isfinite(number) or number <= 0.0:
        raise ValueError(f"{name} must be a finite positive number")
    return number


@dataclass(frozen=True, slots=True)
class MeshSettings:
    """STL/glTF tessellation settings, with units made explicit.

    ``linear_tolerance_mm=None`` selects a scale-aware chordal tolerance equal
    to ``max(1e-7 mm, bounding_box_diagonal_mm * 1e-4)``.  Explicit values are
    never silently clamped.
    """

    linear_tolerance_mm: float | None = None
    angular_tolerance_rad: float = _DEFAULT_ANGULAR_TOLERANCE_RAD

    def __post_init__(self) -> None:
        if self.linear_tolerance_mm is not None:
            _positive_finite(
                self.linear_tolerance_mm, name="linear_tolerance_mm"
            )
        _positive_finite(
            self.angular_tolerance_rad, name="angular_tolerance_rad"
        )


@dataclass(frozen=True, slots=True)
class ShapeMeasurements:
    """Validated measurements recorded in compilation metadata."""

    is_valid: bool
    solid_count: int
    face_count: int
    volume_mm3: float
    bbox_mm: dict[str, list[float]]
    center_of_mass_mm: list[float]
    bounding_box_diagonal_mm: float

    def as_metadata(self) -> dict[str, object]:
        return {
            "bbox_mm": self.bbox_mm,
            "bounding_box_diagonal_mm": self.bounding_box_diagonal_mm,
            "center_of_mass_mm": self.center_of_mass_mm,
            "face_count": self.face_count,
            "is_valid": self.is_valid,
            "solid_count": self.solid_count,
            "volume_mm3": self.volume_mm3,
        }


@dataclass(frozen=True, slots=True)
class _ValidatedShape:
    compound: Any
    measurements: ShapeMeasurements
    solids: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class _FileFootprint:
    sha256: str
    size_bytes: int
    device: int
    inode: int


@dataclass(slots=True)
class _HeldArtifact:
    path: Path
    descriptor: int
    footprint: _FileFootprint


def _stat_identity(info: os.stat_result) -> tuple[int, ...]:
    """Return every stable file-identity field used during hashing."""

    return (
        info.st_dev,
        info.st_ino,
        stat.S_IFMT(info.st_mode),
        info.st_uid,
        info.st_gid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _secure_open_flags(*, directory: bool = False) -> int:
    """Fail closed when the host cannot provide no-follow POSIX opens."""

    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        raise ExportIntegrityError(
            "secure topology export requires POSIX O_NOFOLLOW support"
        )
    if directory and not hasattr(os, "O_DIRECTORY"):
        raise ExportIntegrityError(
            "secure topology export requires POSIX O_DIRECTORY support"
        )
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | os.O_NOFOLLOW
    if directory:
        flags |= os.O_DIRECTORY
    return flags


def _close_descriptor(descriptor: int) -> None:
    """Best-effort close that never masks the primary typed result."""

    try:
        os.close(descriptor)
    except OSError:
        pass


def _acquire_stage_lock(stage: Path) -> int:
    """Serialize cooperating exporters on the exact staging directory inode."""

    descriptor: int | None = None
    lock_failure: tuple[str, BaseException] | None = None
    try:
        import fcntl

        descriptor = os.open(stage, _secure_open_flags(directory=True))
        before = os.fstat(descriptor)
        entry = os.stat(stage, follow_symlinks=False)
        if (
            not stat.S_ISDIR(before.st_mode)
            or _stat_identity(before) != _stat_identity(entry)
        ):
            raise ExportIntegrityError(
                "staging directory changed before transaction lock"
            )
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        after = os.fstat(descriptor)
        entry_after = os.stat(stage, follow_symlinks=False)
        if (
            _stat_identity(before) != _stat_identity(after)
            or _stat_identity(after) != _stat_identity(entry_after)
        ):
            raise ExportIntegrityError(
                "staging directory changed while acquiring transaction lock"
            )
        return descriptor
    except ExportIntegrityError:
        if descriptor is not None:
            _close_descriptor(descriptor)
        raise
    except (ImportError, OSError, ValueError) as exc:
        if descriptor is not None:
            _close_descriptor(descriptor)
        lock_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    if lock_failure is not None:
        kind, cause = lock_failure
        raise ExportWriteError(
            f"cannot lock topology export staging directory: {kind}"
        ) from cause
    raise ExportWriteError("cannot lock topology export staging directory")


def _release_stage_lock(descriptor: int) -> None:
    try:
        import fcntl

        fcntl.flock(descriptor, fcntl.LOCK_UN)
    except (ImportError, OSError):
        pass
    _close_descriptor(descriptor)


def _cadquery(cq_module: Any | None) -> Any:
    if cq_module is not None:
        return cq_module
    import_failure: BaseException | None = None
    try:
        import cadquery as cq
    except Exception as exc:  # native OpenCascade loading can fail arbitrarily
        import_failure = _sanitized_exception_cause(exc)
    if import_failure is not None:
        raise ShapeValidationError("CadQuery is unavailable") from import_failure
    return cq


def _shape_solids(value: object, cq: Any) -> list[Any]:
    try:
        if isinstance(value, cq.Workplane):
            candidates = list(value.vals())
            if not candidates:
                raise ShapeValidationError("CadQuery Workplane contains no shapes")
        elif isinstance(value, cq.Shape):
            candidates = [value]
        else:
            raise ShapeValidationError(
                "geometry must be a CadQuery Shape or Workplane"
            )

        solids: list[Any] = []
        for candidate in candidates:
            if not isinstance(candidate, cq.Shape):
                raise ShapeValidationError(
                    "CadQuery Workplane contains a non-shape object"
                )
            wrapped = getattr(candidate, "wrapped", None)
            if wrapped is None or (
                callable(getattr(wrapped, "IsNull", None)) and wrapped.IsNull()
            ):
                raise ShapeValidationError("geometry contains a null shape")
            candidate_solids = list(candidate.Solids())
            if not candidate_solids and candidate.ShapeType() == "Solid":
                candidate_solids = [candidate]
            if not candidate_solids:
                raise ShapeValidationError(
                    "geometry contains a shape that contributes no solid bodies"
                )
            solids.extend(candidate_solids)
    except ShapeValidationError:
        raise
    except Exception as exc:
        raise ShapeValidationError(
            "cannot enumerate solids in CadQuery geometry"
        ) from exc

    if not solids:
        raise ShapeValidationError("geometry contains no solid bodies")
    return solids


def _finite_sequence(values: list[object], *, name: str) -> list[float]:
    result: list[float] = []
    for value in values:
        if isinstance(value, bool):
            raise ShapeValidationError(f"{name} contains a non-finite coordinate")
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ShapeValidationError(
                f"{name} contains a non-finite coordinate"
            ) from exc
        if not math.isfinite(number) or abs(number) > _MAX_ABS_COORDINATE_MM:
            raise ShapeValidationError(
                f"{name} contains an invalid or out-of-bounds coordinate"
            )
        result.append(number)
    return result


def _validate(value: object, cq: Any) -> _ValidatedShape:
    solids = _shape_solids(value, cq)
    try:
        for index, solid in enumerate(solids):
            if not bool(solid.isValid()):
                raise ShapeValidationError(
                    f"solid {index} has invalid CadQuery topology"
                )
            faces = list(solid.Faces())
            if not faces:
                raise ShapeValidationError(f"solid {index} has no faces")
            try:
                _positive_finite(solid.Volume(), name=f"solid {index} volume")
            except ValueError as exc:
                raise ShapeValidationError(str(exc)) from exc

        compound = (
            solids[0]
            if len(solids) == 1
            else cq.Compound.makeCompound(list(solids))
        )
        if not bool(compound.isValid()):
            raise ShapeValidationError("aggregate geometry has invalid topology")
        faces = list(compound.Faces())
        face_count = len(faces)
        if face_count == 0:
            raise ShapeValidationError("aggregate geometry has no faces")
        if face_count > _MAX_FACE_COUNT:
            raise ShapeValidationError(
                f"geometry exceeds the {_MAX_FACE_COUNT}-face safety limit"
            )
        try:
            volume = _positive_finite(compound.Volume(), name="geometry volume")
        except ValueError as exc:
            raise ShapeValidationError(str(exc)) from exc

        bbox = compound.BoundingBox()
        bounds = _finite_sequence(
            [bbox.xmin, bbox.ymin, bbox.zmin, bbox.xmax, bbox.ymax, bbox.zmax],
            name="bounding box",
        )
        minimum = bounds[:3]
        maximum = bounds[3:]
        if any(lower > upper for lower, upper in zip(minimum, maximum)):
            raise ShapeValidationError(
                "geometry bounding-box minimum exceeds its maximum"
            )
        diagonal = math.sqrt(
            sum((upper - lower) ** 2 for lower, upper in zip(minimum, maximum))
        )
        if not math.isfinite(diagonal) or diagonal <= 0.0:
            raise ShapeValidationError(
                "geometry bounding-box diagonal must be finite and positive"
            )
        center = _finite_sequence(
            list(compound.Center().toTuple()), name="center of mass"
        )
        if len(center) != 3:
            raise ShapeValidationError(
                "geometry center of mass must contain three coordinates"
            )
    except ShapeValidationError:
        raise
    except Exception as exc:
        raise ShapeValidationError("cannot measure CadQuery geometry") from exc

    return _ValidatedShape(
        compound=compound,
        measurements=ShapeMeasurements(
            is_valid=True,
            solid_count=len(solids),
            face_count=face_count,
            volume_mm3=volume,
            bbox_mm={"min": minimum, "max": maximum},
            center_of_mass_mm=center,
            bounding_box_diagonal_mm=diagonal,
        ),
        solids=tuple(solids),
    )


def validate_shape(value: object, cq_module: Any | None = None) -> ShapeMeasurements:
    """Validate geometry without creating any files and return measurements."""

    return _validate(value, _cadquery(cq_module)).measurements


def _descriptor_footprint(
    descriptor: int, path: Path, *, require_nonempty: bool
) -> _FileFootprint:
    hash_failure: tuple[str, BaseException] | None = None
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise ExportIntegrityError(
                f"export artifact is not a regular file: {path.name}"
            )
        if require_nonempty and before.st_size <= 0:
            raise ExportIntegrityError(
                f"export artifact is empty: {path.name}"
            )

        digest = hashlib.sha256()
        size = 0
        os.lseek(descriptor, 0, os.SEEK_SET)
        while chunk := os.read(descriptor, _HASH_CHUNK_SIZE):
            digest.update(chunk)
            size += len(chunk)

        after = os.fstat(descriptor)
        stat_failure: tuple[str, BaseException] | None = None
        try:
            entry = os.stat(path, follow_symlinks=False)
        except (OSError, ValueError) as exc:
            action = (
                "export artifact path disappeared while hashing"
                if isinstance(exc, FileNotFoundError)
                else "cannot inspect export artifact while hashing"
            )
            stat_failure = (
                f"{action}: {path.name}: {_safe_exception_kind(exc)}",
                _sanitized_exception_cause(exc),
            )
        if stat_failure is not None:
            message, cause = stat_failure
            raise ExportIntegrityError(message) from cause
        final = os.fstat(descriptor)
        if (
            not stat.S_ISREG(entry.st_mode)
            or _stat_identity(before) != _stat_identity(after)
            or _stat_identity(after) != _stat_identity(entry)
            or _stat_identity(entry) != _stat_identity(final)
            or size != final.st_size
        ):
            raise ExportIntegrityError(
                f"export artifact changed while hashing: {path.name}"
            )
        return _FileFootprint(
            sha256=digest.hexdigest(),
            size_bytes=size,
            device=final.st_dev,
            inode=final.st_ino,
        )
    except ExportIntegrityError:
        raise
    except (OSError, ValueError) as exc:
        hash_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    if hash_failure is not None:
        kind, cause = hash_failure
        raise ExportIntegrityError(
            f"cannot hash export artifact {path.name}: {kind}"
        ) from cause
    raise ExportIntegrityError(f"cannot hash export artifact {path.name}")


def _stable_file_footprint(
    path: Path, *, require_nonempty: bool
) -> _FileFootprint:
    open_failure: tuple[str, BaseException] | None = None
    try:
        descriptor = os.open(path, _secure_open_flags())
    except (OSError, ValueError) as exc:
        open_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    if open_failure is not None:
        kind, cause = open_failure
        raise ExportIntegrityError(
            f"cannot securely open export artifact {path.name}: {kind}"
        ) from cause
    try:
        return _descriptor_footprint(
            descriptor, path, require_nonempty=require_nonempty
        )
    finally:
        _close_descriptor(descriptor)


def sha256_file(path: str | os.PathLike[str]) -> str:
    """Return the lowercase SHA-256 digest of one stable regular file."""

    return _stable_file_footprint(
        Path(path), require_nonempty=False
    ).sha256


def _resolved_mesh_settings(
    settings: MeshSettings | None, diagonal_mm: float
) -> tuple[float, float, bool]:
    if settings is None:
        settings = MeshSettings()
    if not isinstance(settings, MeshSettings):
        raise ShapeValidationError("mesh_settings must be a MeshSettings value")
    automatic = settings.linear_tolerance_mm is None
    linear = (
        max(
            _LINEAR_TOLERANCE_FLOOR_MM,
            diagonal_mm * _LINEAR_TOLERANCE_SCALE,
        )
        if automatic
        else float(settings.linear_tolerance_mm)
    )
    return linear, float(settings.angular_tolerance_rad), automatic


def _canonical_stage(stage: str | os.PathLike[str]) -> Path:
    path: Path | None = None
    stage_failure: tuple[str, BaseException] | None = None
    try:
        path = Path(stage)
        absolute = Path(os.path.abspath(path))
        if path.is_symlink():
            raise ExportIntegrityError(
                "staging directory must not be a symlink"
            )
        resolved = path.resolve(strict=True)
        info = resolved.stat()
    except ExportIntegrityError:
        raise
    except Exception as exc:
        stage_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    if stage_failure is not None:
        kind, cause = stage_failure
        raise ExportIntegrityError(
            f"staging directory is not accessible: {kind}"
        ) from cause
    if absolute != resolved:
        raise ExportIntegrityError(
            "staging directory must not contain symlinked path components"
        )
    if not stat.S_ISDIR(info.st_mode):
        raise ExportIntegrityError("staging path is not a directory")
    return resolved


def _nofollow_entry(
    path: Path,
    *,
    subject: str,
) -> os.stat_result | None:
    """Observe one directory entry without following it or leaking its path."""

    inspection_failure: tuple[str, BaseException] | None = None
    try:
        return os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        inspection_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    if inspection_failure is not None:
        kind, cause = inspection_failure
        raise ExportIntegrityError(
            f"cannot inspect {subject} {path.name}: {kind}"
        ) from cause
    raise ExportIntegrityError(f"cannot inspect {subject} {path.name}")


def _artifact_absent(path: Path) -> None:
    if _nofollow_entry(path, subject="staging output") is not None:
        raise ExportIntegrityError(
            f"staging output must not pre-exist: {path.name}"
        )


def _read_descriptor_bytes(
    descriptor: int, size: int, *, maximum: int
) -> bytes:
    if size < 0 or size > maximum:
        raise ExportIntegrityError("export artifact exceeds normalization limit")
    os.lseek(descriptor, 0, os.SEEK_SET)
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = os.read(descriptor, min(_HASH_CHUNK_SIZE, remaining))
        if not chunk:
            raise OSError("short read while normalizing export artifact")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _rewrite_descriptor(descriptor: int, payload: bytes | bytearray) -> None:
    os.lseek(descriptor, 0, os.SEEK_SET)
    remaining = memoryview(payload)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0:
            raise OSError("short write while normalizing export artifact")
        remaining = remaining[written:]
    os.ftruncate(descriptor, len(payload))
    os.fsync(descriptor)


def _open_owned_artifact(path: Path) -> tuple[int, os.stat_result]:
    descriptor = os.open(path, _secure_open_flags() | os.O_RDWR)
    try:
        opened = os.fstat(descriptor)
        entry = os.stat(path, follow_symlinks=False)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or _stat_identity(opened) != _stat_identity(entry)
        ):
            raise ExportIntegrityError(
                f"export artifact changed before normalization: {path.name}"
            )
        return descriptor, opened
    except BaseException:
        _close_descriptor(descriptor)
        raise


def _normalize_ocp_gltf(path: Path) -> None:
    """Drop exact duplicate-position triangles from native OCP index streams."""

    descriptors: dict[Path, int] = {}
    normalization_failure: tuple[str, BaseException] | None = None
    try:
        document_descriptor, document_info = _open_owned_artifact(path)
        descriptors[path] = document_descriptor
        raw_document = _read_descriptor_bytes(
            document_descriptor,
            document_info.st_size,
            maximum=_MAX_GLTF_JSON_NORMALIZATION_BYTES,
        )
        try:
            document = json.loads(raw_document)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        if not isinstance(document, dict):
            return
        asset = document.get("asset")
        if (
            not isinstance(asset, dict)
            or not isinstance(asset.get("generator"), str)
            or not asset["generator"].startswith("Open CASCADE Technology ")
        ):
            return

        raw_buffers = document.get("buffers")
        if not isinstance(raw_buffers, list) or not raw_buffers:
            return
        payloads: list[bytearray] = []
        buffer_paths: list[Path] = []
        for record in raw_buffers:
            if not isinstance(record, dict):
                return
            uri = record.get("uri")
            byte_length = record.get("byteLength")
            if (
                not isinstance(uri, str)
                or not uri.endswith(".bin")
                or uri != Path(uri).name
                or "/" in uri
                or "\\" in uri
                or isinstance(byte_length, bool)
                or not isinstance(byte_length, int)
                or byte_length <= 0
            ):
                return
            buffer_path = path.with_name(uri)
            buffer_descriptor, buffer_info = _open_owned_artifact(buffer_path)
            descriptors[buffer_path] = buffer_descriptor
            if buffer_info.st_size != byte_length:
                return
            payloads.append(
                bytearray(
                    _read_descriptor_bytes(
                        buffer_descriptor,
                        buffer_info.st_size,
                        maximum=_MAX_GLTF_BUFFER_NORMALIZATION_BYTES,
                    )
                )
            )
            buffer_paths.append(buffer_path)

        try:
            views = _buffer_views(document, payloads)
            accessors = _accessors(document, views)
        except GltfVerificationError:
            return
        raw_accessors = document.get("accessors")
        raw_meshes = document.get("meshes")
        if not isinstance(raw_accessors, list) or not isinstance(raw_meshes, list):
            return

        changed_buffers: set[int] = set()
        processed_accessors: set[int] = set()
        document_changed = False
        for raw_mesh in raw_meshes:
            if not isinstance(raw_mesh, dict):
                return
            primitives = raw_mesh.get("primitives")
            if not isinstance(primitives, list):
                return
            for primitive in primitives:
                if not isinstance(primitive, dict) or primitive.get("mode", 4) != 4:
                    continue
                attributes = primitive.get("attributes")
                position_index = (
                    attributes.get("POSITION")
                    if isinstance(attributes, dict)
                    else None
                )
                index_accessor_index = primitive.get("indices")
                if (
                    isinstance(position_index, bool)
                    or not isinstance(position_index, int)
                    or isinstance(index_accessor_index, bool)
                    or not isinstance(index_accessor_index, int)
                    or not 0 <= position_index < len(accessors)
                    or not 0 <= index_accessor_index < len(accessors)
                    or index_accessor_index in processed_accessors
                ):
                    continue
                position = accessors[position_index]
                indices = accessors[index_accessor_index]
                index_view = views[indices.buffer_view]
                if (
                    position.component_type != 5126
                    or position.value_type != "VEC3"
                    or indices.value_type != "SCALAR"
                    or indices.component_type not in _GLTF_INDEX_FORMATS
                    or indices.count % 3
                    or index_view.byte_stride is not None
                ):
                    continue

                retained: list[int] = []
                try:
                    for offset in range(0, indices.count, 3):
                        triangle = [
                            _decode_accessor(indices, offset + item, views, payloads)[0]
                            for item in range(3)
                        ]
                        if any(
                            not isinstance(index, int)
                            or not 0 <= index < position.count
                            for index in triangle
                        ):
                            retained = []
                            break
                        points = [
                            _decode_accessor(position, index, views, payloads)
                            for index in triangle
                        ]
                        if (
                            points[0] == points[1]
                            or points[1] == points[2]
                            or points[2] == points[0]
                        ):
                            continue
                        retained.extend(triangle)  # type: ignore[arg-type]
                except GltfVerificationError:
                    continue
                if not retained or len(retained) == indices.count:
                    continue

                code = _GLTF_INDEX_FORMATS[indices.component_type]
                payload = payloads[index_view.buffer]
                write_offset = index_view.byte_offset + indices.byte_offset
                for item_index, index in enumerate(retained):
                    struct.pack_into(
                        f"<{code}",
                        payload,
                        write_offset + item_index * indices.element_size,
                        index,
                    )
                raw_accessor = raw_accessors[index_accessor_index]
                if not isinstance(raw_accessor, dict):
                    return
                raw_accessor["count"] = len(retained)
                if "min" in raw_accessor:
                    raw_accessor["min"] = [min(retained)]
                if "max" in raw_accessor:
                    raw_accessor["max"] = [max(retained)]
                processed_accessors.add(index_accessor_index)
                changed_buffers.add(index_view.buffer)
                document_changed = True

        if not document_changed:
            return
        for buffer_index in sorted(changed_buffers):
            _rewrite_descriptor(
                descriptors[buffer_paths[buffer_index]], payloads[buffer_index]
            )
        serialized = json.dumps(
            document,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        _rewrite_descriptor(document_descriptor, serialized)
    except ExportIntegrityError:
        raise
    except (OSError, ValueError) as exc:
        normalization_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    finally:
        for descriptor in descriptors.values():
            _close_descriptor(descriptor)
    if normalization_failure is not None:
        kind, cause = normalization_failure
        raise ExportIntegrityError(
            f"cannot normalize glTF artifact {path.name}: {kind}"
        ) from cause


def _normalize_binary_stl(path: Path) -> None:
    """Remove exact repeated-vertex records emitted at native surface poles."""

    descriptor: int | None = None
    normalization_failure: tuple[str, BaseException] | None = None
    try:
        descriptor = os.open(path, _secure_open_flags() | os.O_RDWR)
        opened = os.fstat(descriptor)
        entry = os.stat(path, follow_symlinks=False)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or _stat_identity(opened) != _stat_identity(entry)
        ):
            raise ExportIntegrityError(
                f"STL artifact changed before normalization: {path.name}"
            )
        if opened.st_size < _BINARY_STL_HEADER_SIZE:
            return

        os.lseek(descriptor, 0, os.SEEK_SET)
        header = os.read(descriptor, _BINARY_STL_HEADER_SIZE)
        if len(header) != _BINARY_STL_HEADER_SIZE:
            raise OSError("short read while inspecting binary STL header")
        triangle_count = struct.unpack_from("<I", header, 80)[0]
        expected_size = (
            _BINARY_STL_HEADER_SIZE
            + triangle_count * _BINARY_STL_TRIANGLE_SIZE
        )
        if expected_size != opened.st_size:
            return

        write_offset = _BINARY_STL_HEADER_SIZE
        retained_count = 0
        for triangle_index in range(triangle_count):
            read_offset = (
                _BINARY_STL_HEADER_SIZE
                + triangle_index * _BINARY_STL_TRIANGLE_SIZE
            )
            os.lseek(descriptor, read_offset, os.SEEK_SET)
            record = os.read(descriptor, _BINARY_STL_TRIANGLE_SIZE)
            if len(record) != _BINARY_STL_TRIANGLE_SIZE:
                raise OSError("short read while normalizing binary STL")
            values = _BINARY_STL_TRIANGLE.unpack(record)
            vertices = (
                tuple(values[3:6]),
                tuple(values[6:9]),
                tuple(values[9:12]),
            )
            if (
                vertices[0] == vertices[1]
                or vertices[1] == vertices[2]
                or vertices[2] == vertices[0]
            ):
                continue
            if write_offset != read_offset:
                os.lseek(descriptor, write_offset, os.SEEK_SET)
                remaining = memoryview(record)
                while remaining:
                    written = os.write(descriptor, remaining)
                    if written <= 0:
                        raise OSError("short write while normalizing binary STL")
                    remaining = remaining[written:]
            retained_count += 1
            write_offset += _BINARY_STL_TRIANGLE_SIZE

        if retained_count != triangle_count:
            os.lseek(descriptor, 80, os.SEEK_SET)
            count_bytes = struct.pack("<I", retained_count)
            if os.write(descriptor, count_bytes) != len(count_bytes):
                raise OSError("short write while updating binary STL count")
            os.ftruncate(descriptor, write_offset)
            os.fsync(descriptor)

        final = os.fstat(descriptor)
        final_entry = os.stat(path, follow_symlinks=False)
        if (
            not stat.S_ISREG(final.st_mode)
            or final.st_nlink != 1
            or _stat_identity(final) != _stat_identity(final_entry)
        ):
            raise ExportIntegrityError(
                f"STL artifact changed during normalization: {path.name}"
            )
    except ExportIntegrityError:
        raise
    except (OSError, ValueError) as exc:
        normalization_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    finally:
        if descriptor is not None:
            _close_descriptor(descriptor)
    if normalization_failure is not None:
        kind, cause = normalization_failure
        raise ExportIntegrityError(
            f"cannot normalize STL artifact {path.name}: {kind}"
        ) from cause


def _safe_stem(stem: object) -> str:
    if not isinstance(stem, str) or not _SAFE_STEM.fullmatch(stem):
        raise ExportIntegrityError(
            "export stem must contain only letters, digits, underscores, or hyphens"
        )
    return stem


def _export_required(
    cq: Any,
    validated: _ValidatedShape,
    private_root: Path,
    stem: str,
    *,
    linear_tolerance_mm: float,
    angular_tolerance_rad: float,
) -> tuple[Path, Path, Path]:
    step_path = private_root / f"{stem}.step"
    stl_path = private_root / f"{stem}.stl"
    gltf_path = private_root / f"{stem}.gltf"

    step_failure: tuple[str, BaseException] | None = None
    try:
        cq.exporters.export(
            validated.compound,
            str(step_path),
            exportType="STEP",
            opt={"precision_mode": 1, "write_pcurves": True},
        )
    except Exception as exc:
        step_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    if step_failure is not None:
        kind, cause = step_failure
        raise ExportWriteError(
            f"STEP export failed for {step_path.name}: {kind}"
        ) from cause
    _stable_file_footprint(step_path, require_nonempty=True)

    stl_failure: tuple[str, BaseException] | None = None
    try:
        cq.exporters.export(
            validated.compound,
            str(stl_path),
            exportType="STL",
            tolerance=linear_tolerance_mm,
            angularTolerance=angular_tolerance_rad,
        )
    except Exception as exc:
        stl_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    if stl_failure is not None:
        kind, cause = stl_failure
        raise ExportWriteError(
            f"STL export failed for {stl_path.name}: {kind}"
        ) from cause
    _normalize_binary_stl(stl_path)
    _stable_file_footprint(stl_path, require_nonempty=True)

    gltf_failure: tuple[str, BaseException] | None = None
    try:
        assembly = cq.Assembly()
        assembly.add(validated.compound, name=stem)
        assembly.save(
            str(gltf_path),
            exportType="GLTF",
            tolerance=linear_tolerance_mm,
            angularTolerance=angular_tolerance_rad,
        )
    except Exception as exc:
        gltf_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    if gltf_failure is not None:
        kind, cause = gltf_failure
        raise ExportWriteError(
            f"GLTF export failed for {gltf_path.name}: {kind}"
        ) from cause
    if getattr(cq, "__name__", None) == "cadquery":
        _normalize_ocp_gltf(gltf_path)
    _stable_file_footprint(gltf_path, require_nonempty=True)
    return step_path, stl_path, gltf_path


def _measurements_close(
    before: ShapeMeasurements, after: ShapeMeasurements
) -> bool:
    if (
        before.solid_count != after.solid_count
        or before.face_count != after.face_count
    ):
        return False
    vector_pairs = [
        (before.bbox_mm["min"], after.bbox_mm["min"]),
        (before.bbox_mm["max"], after.bbox_mm["max"]),
        (before.center_of_mass_mm, after.center_of_mass_mm),
    ]
    return (
        math.isclose(
            before.volume_mm3,
            after.volume_mm3,
            rel_tol=1.0e-9,
            abs_tol=0.0,
        )
        and math.isclose(
            before.bounding_box_diagonal_mm,
            after.bounding_box_diagonal_mm,
            rel_tol=1.0e-9,
            abs_tol=1.0e-7,
        )
        and all(
            math.isclose(left, right, rel_tol=1.0e-9, abs_tol=1.0e-7)
            for left_values, right_values in vector_pairs
            for left, right in zip(left_values, right_values)
        )
    )


def _verify_step(
    cq: Any, step_path: Path, expected: ShapeMeasurements
) -> None:
    before = _stable_file_footprint(step_path, require_nonempty=True)
    failure: tuple[str, BaseException] | None = None
    try:
        imported = cq.importers.importStep(str(step_path))
        actual = _validate(imported, cq).measurements
    except ShapeValidationError as exc:
        failure = (
            f"STEP re-import produced invalid geometry: {step_path.name}",
            _sanitized_exception_cause(exc),
        )
    except Exception as exc:
        failure = (
            f"STEP re-import failed for {step_path.name}: "
            f"{_safe_exception_kind(exc)}",
            _sanitized_exception_cause(exc),
        )
    if failure is not None:
        message, cause = failure
        raise ExportIntegrityError(message) from cause
    if not _measurements_close(expected, actual):
        raise ExportIntegrityError(
            f"STEP re-import changed geometry: {step_path.name}; "
            "expected("
            f"solid_count={expected.solid_count}, "
            f"face_count={expected.face_count}, "
            f"volume_mm3={expected.volume_mm3:.17g}"
            "); actual("
            f"solid_count={actual.solid_count}, "
            f"face_count={actual.face_count}, "
            f"volume_mm3={actual.volume_mm3:.17g}"
            "); expected_spatial("
            f"bbox_min_mm={expected.bbox_mm['min']}, "
            f"bbox_max_mm={expected.bbox_mm['max']}, "
            f"bbox_diagonal_mm={expected.bounding_box_diagonal_mm:.17g}, "
            f"center_of_mass_mm={expected.center_of_mass_mm}"
            "); actual_spatial("
            f"bbox_min_mm={actual.bbox_mm['min']}, "
            f"bbox_max_mm={actual.bbox_mm['max']}, "
            f"bbox_diagonal_mm={actual.bounding_box_diagonal_mm:.17g}, "
            f"center_of_mass_mm={actual.center_of_mass_mm}"
            ")"
        )
    after = _stable_file_footprint(step_path, require_nonempty=True)
    if (before.sha256, before.size_bytes) != (after.sha256, after.size_bytes):
        raise ExportIntegrityError(
            f"STEP bytes changed during re-import verification: {step_path.name}"
        )


def _artifact_format(name: str, stem: str) -> str:
    if name == f"{stem}.step":
        return "STEP"
    if name == f"{stem}.stl":
        return "STL"
    if name == f"{stem}.gltf":
        return "GLTF"
    return "GLTF_RESOURCE"


def _collect_private_artifacts(
    private_root: Path,
    stem: str,
    *,
    gltf_resources: frozenset[str],
) -> dict[str, tuple[Path, _FileFootprint]]:
    poisoned_metadata = private_root / _METADATA_FILENAME
    if (
        _nofollow_entry(
            poisoned_metadata,
            subject="private export entry",
        )
        is not None
    ):
        raise MetadataWriteError(
            "exporter created the reserved compilation metadata path"
        )

    primary = {f"{stem}.step", f"{stem}.stl", f"{stem}.gltf"}
    declared_resources = set(gltf_resources)
    collisions = sorted(primary & declared_resources)
    if collisions:
        raise ExportIntegrityError(
            f"GLTF resources collide with primary artifacts: {', '.join(collisions)}"
        )
    expected = primary | declared_resources
    artifacts: dict[str, tuple[Path, _FileFootprint]] = {}
    inspection_failure: tuple[str, BaseException] | None = None
    try:
        entries = sorted(private_root.iterdir(), key=lambda path: path.name)
    except (OSError, ValueError) as exc:
        inspection_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    if inspection_failure is not None:
        kind, cause = inspection_failure
        raise ExportIntegrityError(
            f"cannot inspect private export directory: {kind}"
        ) from cause
    for path in entries:
        if path.name.startswith(".") or path.name == _METADATA_FILENAME:
            raise ExportIntegrityError(
                f"exporter created a reserved artifact name: {path.name}"
            )
        if "/" in path.name or "\\" in path.name:
            raise ExportIntegrityError(
                f"exporter created an unsafe artifact name: {path.name}"
            )
        artifacts[path.name] = (
            path,
            _stable_file_footprint(path, require_nonempty=True),
        )
    missing = sorted(expected - artifacts.keys())
    if missing:
        raise ExportIntegrityError(
            f"exporter omitted required artifacts: {', '.join(missing)}"
        )
    unexpected = sorted(artifacts.keys() - expected)
    if unexpected:
        raise ExportIntegrityError(
            f"exporter created undeclared artifacts: {', '.join(unexpected)}"
        )
    return artifacts


def _fsync_directory(path: Path) -> None:
    open_failure: tuple[str, BaseException] | None = None
    try:
        descriptor = os.open(path, _secure_open_flags(directory=True))
    except ExportIntegrityError:
        raise
    except (OSError, ValueError) as exc:
        open_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    if open_failure is not None:
        kind, cause = open_failure
        raise ExportWriteError(
            f"cannot open staging directory for durability: {kind}"
        ) from cause
    sync_failure: tuple[str, BaseException] | None = None
    try:
        try:
            os.fsync(descriptor)
        except (OSError, ValueError) as exc:
            sync_failure = (
                _safe_exception_kind(exc),
                _sanitized_exception_cause(exc),
            )
    finally:
        _close_descriptor(descriptor)
    if sync_failure is not None:
        kind, cause = sync_failure
        raise ExportWriteError(
            f"cannot make staging directory durable: {kind}"
        ) from cause


def _remove_owned_entry(
    path: Path,
    footprint: _FileFootprint,
    *,
    missing_ok: bool,
) -> bool:
    """Remove one exact inode and report whether its directory needs fsync.

    A permitted absence still returns ``True``: callers know this entry was
    previously linked and must make the observed absence durable.
    """

    absence_failure: tuple[str, BaseException] | None = None
    removal_failure: tuple[str, BaseException] | None = None
    try:
        entry = os.stat(path, follow_symlinks=False)
        if (
            not stat.S_ISREG(entry.st_mode)
            or entry.st_dev != footprint.device
            or entry.st_ino != footprint.inode
        ):
            raise ExportIntegrityError(
                f"owned staging entry changed identity: {path.name}"
            )
        path.unlink()
    except FileNotFoundError as exc:
        if missing_ok:
            return True
        absence_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    except ExportIntegrityError:
        raise
    except (OSError, ValueError) as exc:
        removal_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    if absence_failure is not None:
        kind, cause = absence_failure
        raise ExportIntegrityError(
            f"owned staging entry disappeared: {path.name}: {kind}"
        ) from cause
    if removal_failure is not None:
        kind, cause = removal_failure
        raise ExportWriteError(
            f"cannot remove owned staging entry {path.name}: {kind}"
        ) from cause
    return True


def _rollback_owned_artifacts(
    stage: Path, published: dict[str, _FileFootprint]
) -> None:
    failures: list[str] = []
    changed = False
    for name, footprint in published.items():
        try:
            changed = (
                _remove_owned_entry(
                    stage / name,
                    footprint,
                    missing_ok=True,
                )
                or changed
            )
        except GeometryExportError as exc:
            failures.append(f"{name}: {exc}")
    if changed:
        try:
            _fsync_directory(stage)
        except GeometryExportError as exc:
            failures.append(f"directory fsync: {exc}")
    if failures:
        raise ExportRollbackError("; ".join(failures))


def _identify_private_directory(private_root: Path) -> os.stat_result:
    """Prove a newly created private path still names its opened directory."""

    descriptor: int | None = None
    identity: os.stat_result | None = None
    identity_failure: tuple[str, BaseException] | None = None
    try:
        descriptor = os.open(
            private_root,
            _secure_open_flags(directory=True),
        )
        before = os.fstat(descriptor)
        entry = os.stat(private_root, follow_symlinks=False)
        after = os.fstat(descriptor)
        if (
            not stat.S_ISDIR(before.st_mode)
            or not stat.S_ISDIR(entry.st_mode)
            or _stat_identity(before) != _stat_identity(entry)
            or _stat_identity(entry) != _stat_identity(after)
        ):
            raise ExportIntegrityError(
                "private export directory changed before ownership proof"
            )
        identity = after
    except GeometryExportError as exc:
        identity_failure = (str(exc), exc)
    except Exception as exc:
        identity_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    finally:
        if descriptor is not None:
            _close_descriptor(descriptor)
    if identity_failure is not None:
        detail, cause = identity_failure
        raise ExportRollbackError(
            f"cannot prove ownership of private export directory: {detail}"
        ) from cause
    if identity is None:
        raise ExportRollbackError(
            "cannot prove ownership of private export directory"
        )
    return identity


def _remove_private_directory(
    stage: Path, private_root: Path, *, device: int, inode: int
) -> None:
    inspection_failure: tuple[str, BaseException] | None = None
    try:
        entry = os.stat(private_root, follow_symlinks=False)
    except FileNotFoundError:
        return
    except (OSError, ValueError) as exc:
        inspection_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    if inspection_failure is not None:
        kind, cause = inspection_failure
        raise ExportRollbackError(
            f"cannot inspect private export directory: {kind}"
        ) from cause
    if (
        not stat.S_ISDIR(entry.st_mode)
        or entry.st_dev != device
        or entry.st_ino != inode
    ):
        raise ExportRollbackError(
            "private export directory changed identity before cleanup"
        )
    cleanup_failure: tuple[str, BaseException] | None = None
    try:
        shutil.rmtree(private_root)
        _fsync_directory(stage)
    except GeometryExportError as exc:
        cleanup_failure = (str(exc), exc)
    except (OSError, ValueError) as exc:
        cleanup_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    if cleanup_failure is not None:
        detail, cause = cleanup_failure
        raise ExportRollbackError(
            f"cannot remove private export directory: {detail}"
        ) from cause


def _publish_artifacts(
    stage: Path,
    artifacts: dict[str, tuple[Path, _FileFootprint]],
) -> dict[str, _FileFootprint]:
    published: dict[str, _FileFootprint] = {}
    stable_result: dict[str, _FileFootprint] | None = None
    primary_failure: BaseException | None = None
    try:
        for name, (private_path, footprint) in artifacts.items():
            destination = stage / name
            _artifact_absent(destination)
            publication_failure: tuple[str, BaseException] | None = None
            try:
                os.link(private_path, destination, follow_symlinks=False)
                # The successful link owns this known source inode.  Record it
                # before any fallible observation of the destination path.
                published[name] = footprint
                entry = os.stat(destination, follow_symlinks=False)
                if (
                    not stat.S_ISREG(entry.st_mode)
                    or entry.st_dev != footprint.device
                    or entry.st_ino != footprint.inode
                ):
                    raise ExportIntegrityError(
                        f"private export changed during publication: {name}"
                    )
                private_path.unlink()
            except ExportIntegrityError:
                raise
            except (OSError, ValueError) as exc:
                publication_failure = (
                    _safe_exception_kind(exc),
                    _sanitized_exception_cause(exc),
                )
            if publication_failure is not None:
                kind, cause = publication_failure
                raise ExportWriteError(
                    f"cannot publish export artifact {name}: {kind}"
                ) from cause
        _fsync_directory(stage)

        stable: dict[str, _FileFootprint] = {}
        for name in published:
            expected = artifacts[name][1]
            actual = _stable_file_footprint(
                stage / name, require_nonempty=True
            )
            if (
                actual.sha256 != expected.sha256
                or actual.size_bytes != expected.size_bytes
                or actual.device != expected.device
                or actual.inode != expected.inode
            ):
                raise ExportIntegrityError(
                    f"published export bytes do not match staged bytes: {name}"
                )
            stable[name] = actual
        stable_result = stable
    except BaseException as exc:
        primary_failure = exc

    if primary_failure is not None:
        rollback_failure: ExportRollbackError | None = None
        try:
            _rollback_owned_artifacts(stage, published)
        except ExportRollbackError as rollback_exc:
            rollback_failure = rollback_exc
        if rollback_failure is not None:
            rollback_cause = (
                primary_failure
                if isinstance(primary_failure, GeometryExportError)
                else _sanitized_exception_cause(primary_failure)
            )
            raise rollback_failure from rollback_cause
        raise primary_failure
    if stable_result is None:
        raise ExportIntegrityError("artifact publication produced no result")
    return stable_result


def _same_footprint(left: _FileFootprint, right: _FileFootprint) -> bool:
    return (
        left.sha256 == right.sha256
        and left.size_bytes == right.size_bytes
        and left.device == right.device
        and left.inode == right.inode
    )


def _close_held_artifacts(held: dict[str, _HeldArtifact]) -> None:
    for artifact in held.values():
        _close_descriptor(artifact.descriptor)
    held.clear()


def _seal_and_rehash(
    stage: Path, held: dict[str, _HeldArtifact]
) -> dict[str, _FileFootprint]:
    refreshed: dict[str, _FileFootprint] = {}
    for name, artifact in held.items():
        freeze_failure: tuple[str, BaseException] | None = None
        try:
            current = os.fstat(artifact.descriptor)
            if not stat.S_ISREG(current.st_mode) or current.st_nlink != 1:
                raise ExportIntegrityError(
                    f"published export must have exactly one regular-file link: {name}"
                )
            os.fchmod(artifact.descriptor, 0o444)
            os.fsync(artifact.descriptor)
        except ExportIntegrityError:
            raise
        except (OSError, ValueError) as exc:
            freeze_failure = (
                _safe_exception_kind(exc),
                _sanitized_exception_cause(exc),
            )
        if freeze_failure is not None:
            kind, cause = freeze_failure
            raise ExportWriteError(
                f"cannot freeze published export artifact {name}: {kind}"
            ) from cause
        actual = _descriptor_footprint(
            artifact.descriptor,
            artifact.path,
            require_nonempty=True,
        )
        if not _same_footprint(actual, artifact.footprint):
            raise ExportIntegrityError(
                f"published export changed before metadata commit: {name}"
            )
        artifact.footprint = actual
        refreshed[name] = actual
    _fsync_directory(stage)
    return refreshed


def _hold_published_artifacts(
    stage: Path, published: dict[str, _FileFootprint]
) -> dict[str, _HeldArtifact]:
    held: dict[str, _HeldArtifact] = {}
    try:
        for name, expected in published.items():
            path = stage / name
            open_failure: tuple[str, BaseException] | None = None
            try:
                descriptor = os.open(path, _secure_open_flags())
            except (OSError, ValueError) as exc:
                open_failure = (
                    _safe_exception_kind(exc),
                    _sanitized_exception_cause(exc),
                )
            if open_failure is not None:
                kind, cause = open_failure
                raise ExportIntegrityError(
                    f"cannot retain published export artifact {name}: {kind}"
                ) from cause
            held[name] = _HeldArtifact(
                path=path,
                descriptor=descriptor,
                footprint=expected,
            )
            inspection_failure: tuple[str, BaseException] | None = None
            try:
                current = os.fstat(descriptor)
            except (OSError, ValueError) as exc:
                inspection_failure = (
                    _safe_exception_kind(exc),
                    _sanitized_exception_cause(exc),
                )
            if inspection_failure is not None:
                kind, cause = inspection_failure
                raise ExportIntegrityError(
                    f"cannot inspect published export artifact {name}: {kind}"
                ) from cause
            if (
                not stat.S_ISREG(current.st_mode)
                or current.st_nlink != 1
                or current.st_dev != expected.device
                or current.st_ino != expected.inode
            ):
                raise ExportIntegrityError(
                    f"published export path changed before sealing: {name}"
                )
        _seal_and_rehash(stage, held)
        return held
    except BaseException:
        _close_held_artifacts(held)
        raise


def _serialize_metadata(metadata: dict[str, object]) -> bytes:
    try:
        return (
            json.dumps(
                metadata,
                allow_nan=False,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError) as exc:
        raise MetadataWriteError(
            f"compilation metadata is not canonical JSON: {exc}"
        ) from exc


def _publish_metadata(
    stage: Path, metadata: dict[str, object]
) -> _FileFootprint:
    destination = stage / _METADATA_FILENAME
    if destination.exists() or destination.is_symlink():
        raise MetadataWriteError(
            f"metadata path must not pre-exist: {_METADATA_FILENAME}"
        )
    serialized = _serialize_metadata(metadata)
    descriptor: int | None = None
    temporary: Path | None = None
    temporary_owner: _FileFootprint | None = None
    footprint: _FileFootprint | None = None
    destination_published = False
    committed = False
    try:
        descriptor, raw_path = tempfile.mkstemp(
            prefix=f".{_METADATA_FILENAME}.", suffix=".tmp", dir=stage
        )
        temporary = Path(raw_path)
        created = os.fstat(descriptor)
        temporary_owner = _FileFootprint(
            sha256="",
            size_bytes=created.st_size,
            device=created.st_dev,
            inode=created.st_ino,
        )
        view = memoryview(serialized)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise OSError("short write while serializing metadata")
            view = view[written:]
        os.fchmod(descriptor, 0o444)
        os.fsync(descriptor)
        footprint = _descriptor_footprint(
            descriptor, temporary, require_nonempty=True
        )
        os.link(temporary, destination, follow_symlinks=False)
        destination_published = True
        installed = os.stat(destination, follow_symlinks=False)
        if (
            not stat.S_ISREG(installed.st_mode)
            or installed.st_dev != footprint.device
            or installed.st_ino != footprint.inode
        ):
            raise ExportIntegrityError(
                f"metadata path changed during publication: {_METADATA_FILENAME}"
            )
        if temporary_owner is None or not _remove_owned_entry(
            temporary,
            temporary_owner,
            missing_ok=False,
        ):
            raise ExportIntegrityError(
                "metadata temporary path changed during publication"
            )
        temporary = None
        _fsync_directory(stage)
        final = _descriptor_footprint(
            descriptor, destination, require_nonempty=True
        )
        if not _same_footprint(final, footprint):
            raise ExportIntegrityError(
                f"metadata bytes changed during publication: {_METADATA_FILENAME}"
            )
        committed = True
        return final
    except MetadataWriteError:
        raise
    except (OSError, ExportIntegrityError, ExportWriteError) as exc:
        raise MetadataWriteError(
            f"cannot publish {_METADATA_FILENAME}: {exc}"
        ) from exc
    finally:
        rollback_error: GeometryExportError | None = None
        rollback_changed = False
        if not committed:
            try:
                if destination_published and footprint is not None:
                    rollback_changed = (
                        _remove_owned_entry(
                            destination,
                            footprint,
                            missing_ok=True,
                        )
                        or rollback_changed
                    )
                if temporary is not None:
                    if temporary_owner is not None:
                        rollback_changed = (
                            _remove_owned_entry(
                                temporary,
                                temporary_owner,
                                missing_ok=True,
                            )
                            or rollback_changed
                        )
                    elif descriptor is not None:
                        current = os.fstat(descriptor)
                        entry = os.stat(temporary, follow_symlinks=False)
                        if (
                            current.st_dev != entry.st_dev
                            or current.st_ino != entry.st_ino
                        ):
                            raise ExportIntegrityError(
                                "metadata temporary path changed before rollback"
                            )
                        temporary.unlink()
                        rollback_changed = True
                if rollback_changed:
                    _fsync_directory(stage)
            except OSError as exc:
                rollback_error = ExportWriteError(
                    f"cannot inspect metadata rollback entries: {exc}"
                )
            except GeometryExportError as exc:
                rollback_error = exc
        if descriptor is not None:
            _close_descriptor(descriptor)
        if rollback_error is not None:
            raise MetadataRollbackError(
                f"cannot durably roll back {_METADATA_FILENAME}"
            ) from rollback_error


def _export_validated_bundle(
    cq: Any,
    validated: _ValidatedShape,
    stage: Path,
    *,
    safe_stem: str,
    linear: float,
    angular: float,
    automatic: bool,
) -> dict[str, object]:
    for name in (
        f"{safe_stem}.step",
        f"{safe_stem}.stl",
        f"{safe_stem}.gltf",
    ):
        _artifact_absent(stage / name)
    metadata_path = stage / _METADATA_FILENAME
    if metadata_path.exists() or metadata_path.is_symlink():
        raise MetadataWriteError(
            f"metadata path must not pre-exist: {_METADATA_FILENAME}"
        )

    creation_failure: tuple[str, BaseException] | None = None
    try:
        private_root = Path(
            tempfile.mkdtemp(prefix=f".{safe_stem}-export-", dir=stage)
        )
    except Exception as exc:
        creation_failure = (
            _safe_exception_kind(exc),
            _sanitized_exception_cause(exc),
        )
    if creation_failure is not None:
        kind, cause = creation_failure
        raise ExportWriteError(
            f"cannot create private export directory: {kind}"
        ) from cause
    private_info = _identify_private_directory(private_root)

    published: dict[str, _FileFootprint] = {}
    held: dict[str, _HeldArtifact] = {}
    try:
        step_path, stl_path, gltf_path = _export_required(
            cq,
            validated,
            private_root,
            safe_stem,
            linear_tolerance_mm=linear,
            angular_tolerance_rad=angular,
        )
        _verify_step(cq, step_path, validated.measurements)
        try:
            if validated.measurements.solid_count == 1:
                stl_measurements = verify_stl_mesh(
                    stl_path,
                    expected_volume_mm3=validated.measurements.volume_mm3,
                )
            else:
                with tempfile.TemporaryDirectory(
                    prefix=".body-stl-",
                    dir=private_root,
                ) as body_root:
                    body_meshes: list[tuple[Path, float]] = []
                    for index, solid in enumerate(validated.solids):
                        body_path = Path(body_root) / f"body-{index:04d}.stl"
                        try:
                            cq.exporters.export(
                                solid,
                                str(body_path),
                                exportType="STL",
                                tolerance=linear,
                                angularTolerance=angular,
                            )
                        except Exception as exc:
                            raise ExportWriteError(
                                f"per-body STL export failed for body {index}: "
                                f"{_safe_exception_kind(exc)}"
                            ) from _sanitized_exception_cause(exc)
                        _normalize_binary_stl(body_path)
                        _stable_file_footprint(body_path, require_nonempty=True)
                        body_meshes.append(
                            (
                                body_path,
                                _positive_finite(
                                    solid.Volume(),
                                    name=f"solid {index} volume",
                                ),
                            )
                        )
                    stl_measurements = verify_stl_body_meshes(
                        body_meshes,
                        expected_solid_count=validated.measurements.solid_count,
                        expected_total_volume_mm3=validated.measurements.volume_mm3,
                    )
        except StlVerificationError as exc:
            # Render the bounded diagnostic before rollback removes the private
            # STL. The outer driver can then preserve measured edge endpoints and
            # incidence rather than reconstructing only a lower bound afterward.
            diagnostic = diagnose_cadquery_exception(exc, None)
            if diagnostic is not None:
                _error_type, error = diagnostic
                raise ExportIntegrityError(error) from exc
            raise ExportIntegrityError(
                f"STL mesh verification failed for {stl_path.name}: {exc}"
            ) from exc
        try:
            gltf_verification = verify_gltf_mesh(gltf_path)
        except GltfVerificationError as exc:
            raise ExportIntegrityError(
                f"GLTF mesh verification failed for {gltf_path.name}: {exc}"
            ) from exc
        private_artifacts = _collect_private_artifacts(
            private_root,
            safe_stem,
            gltf_resources=gltf_verification.local_resources,
        )
        for name in private_artifacts:
            _artifact_absent(stage / name)
        published = _publish_artifacts(stage, private_artifacts)
        retirement_failure: tuple[str, BaseException] | None = None
        try:
            private_root.rmdir()
        except (OSError, ValueError) as exc:
            retirement_failure = (
                _safe_exception_kind(exc),
                _sanitized_exception_cause(exc),
            )
        if retirement_failure is not None:
            kind, cause = retirement_failure
            raise ExportWriteError(
                f"cannot retire private export directory: {kind}"
            ) from cause

        held = _hold_published_artifacts(stage, published)
        sealed = {
            name: artifact.footprint for name, artifact in held.items()
        }
        metadata: dict[str, object] = {
            "artifacts": {
                name: {
                    "format": _artifact_format(name, safe_stem),
                    "sha256": footprint.sha256,
                    "size_bytes": footprint.size_bytes,
                }
                for name, footprint in sorted(sealed.items())
            },
            "checks": [
                {"code": "artifact_manifest_integrity", "status": "passed"},
                {"code": "gltf_mesh_integrity", "status": "passed"},
                {"code": "shape_sanity", "status": "passed"},
                {"code": "step_reimport", "status": "passed"},
                {"code": "stl_mesh_integrity", "status": "passed"},
            ],
            "mesh": {
                "angular_tolerance_rad": angular,
                "linear_tolerance_auto_scaled": automatic,
                "linear_tolerance_floor_mm": (
                    _LINEAR_TOLERANCE_FLOOR_MM if automatic else None
                ),
                "linear_tolerance_mm": linear,
                "linear_tolerance_policy": (
                    _LINEAR_TOLERANCE_POLICY if automatic else "explicit"
                ),
                "linear_tolerance_scale": (
                    _LINEAR_TOLERANCE_SCALE if automatic else None
                ),
                "gltf_verification": (
                    gltf_verification.measurements.as_metadata()
                ),
                "stl_verification": stl_measurements.as_metadata(),
            },
            "schema_version": 1,
            "shape": validated.measurements.as_metadata(),
            "step_reimport_verified": True,
            "units": {
                "angle": "rad",
                "length": "mm",
                "volume": "mm3",
            },
        }
        final_precommit = _seal_and_rehash(stage, held)
        if set(final_precommit) != set(sealed) or any(
            not _same_footprint(final_precommit[name], sealed[name])
            for name in sealed
        ):
            raise ExportIntegrityError(
                "published export bundle changed before metadata commit"
            )
        # The commit marker is the final fallible publication operation.
        _publish_metadata(stage, metadata)
        return metadata
    except BaseException as exc:
        rollback_failures: list[str] = []
        marker_visible = metadata_path.exists() or metadata_path.is_symlink()
        # Never remove artifacts beneath a visible commit marker.  If marker
        # rollback itself failed, preserving the bundle is safer than leaving
        # authoritative metadata that names files we then delete.
        if not marker_visible and not isinstance(exc, MetadataRollbackError):
            try:
                _rollback_owned_artifacts(stage, published)
            except ExportRollbackError as rollback_exc:
                rollback_failures.append(str(rollback_exc))
        try:
            _remove_private_directory(
                stage,
                private_root,
                device=private_info.st_dev,
                inode=private_info.st_ino,
            )
        except ExportRollbackError as rollback_exc:
            rollback_failures.append(str(rollback_exc))
        if rollback_failures:
            raise ExportRollbackError("; ".join(rollback_failures)) from exc
        raise
    finally:
        _close_held_artifacts(held)


def export_geometry_bundle(
    value: object,
    staging_dir: str | os.PathLike[str],
    *,
    stem: str = "raw_geometry",
    mesh_settings: MeshSettings | None = None,
    cq_module: Any | None = None,
) -> dict[str, object]:
    """Validate, export, hash, and atomically commit one geometry bundle."""

    cq = _cadquery(cq_module)
    validated = _validate(value, cq)  # validation must precede all writes
    safe_stem = _safe_stem(stem)
    if safe_stem != "raw_geometry":
        raise ExportIntegrityError(
            "Track 13 exports must use the canonical 'raw_geometry' stem"
        )
    linear, angular, automatic = _resolved_mesh_settings(
        mesh_settings, validated.measurements.bounding_box_diagonal_mm
    )
    stage = _canonical_stage(staging_dir)
    stage_lock = _acquire_stage_lock(stage)
    try:
        return _export_validated_bundle(
            cq,
            validated,
            stage,
            safe_stem=safe_stem,
            linear=linear,
            angular=angular,
            automatic=automatic,
        )
    finally:
        _release_stage_lock(stage_lock)


export_geometry = export_geometry_bundle


__all__ = [
    "ExportIntegrityError",
    "ExportRollbackError",
    "ExportWriteError",
    "GeometryExportError",
    "MeshSettings",
    "MetadataRollbackError",
    "MetadataWriteError",
    "ShapeMeasurements",
    "ShapeValidationError",
    "export_geometry",
    "export_geometry_bundle",
    "sha256_file",
    "validate_shape",
]
