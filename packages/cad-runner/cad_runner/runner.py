"""Contained CAD execution with a strict geometry-facts protocol."""

from __future__ import annotations

import json
import hashlib
import math
import os
import re
import shutil
import stat
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cad_runner.containment import (
    DEFAULT_LIMITS,
    ContainedProcessResult,
    ContainmentUnavailable,
    TrustMode,
    _run_contained,
    resource_limit_diagnostic,
)
from cad_runner.source_policy import MAX_SOURCE_BYTES, SourcePolicyError, validate_source
from cad_runner.subprocess_entry import CONTAINMENT_SETUP_EXIT

DEFAULT_TIMEOUT_S = 120
MAX_CONFIG_BYTES = 2 * 1024 * 1024
MAX_REFERENCE_STEP_BYTES = 64 * 1024 * 1024
MAX_REFERENCE_HOLE_PROBES = 256
MAX_COLLECTION_ITEMS = 4096
MAX_JSON_DEPTH = 16
MAX_STRING_BYTES = 256 * 1024
MAX_GENERATED_PROBES = 256
MAX_GENERATED_TIMEOUT_S = 600
MAX_GENERATED_ARTIFACT_BYTES = 64 * 1024 * 1024
# A generated request may describe one part or a bounded collection of parts.
MAX_GENERATED_ARTIFACT_BODIES = 64
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_REFERENCE_FACT_KEYS = {
    "artifact_id",
    "bbox_mm",
    "body_id",
    "center_of_mass_mm",
    "coordinate_convention",
    "is_valid",
    "kind",
    "length_unit",
    "obb_mm",
    "pose",
    "posed_export",
    "solid_policy",
    "solid_count",
    "solids",
    "source_datum_id",
    "source_sha256",
    "source_size_bytes",
    "target_frame_id",
    "transform_id",
    "volume_mm3",
}
_REFERENCE_MEASUREMENT_FACT_KEYS = {
    "bounding_box_mm",
    "center_of_mass_mm",
    "coordinate_convention",
    # Scalar censuses of the two feature families. Registered here deliberately:
    # this set is an exact-match contract, so a new measurement has to be declared
    # rather than smuggled in, and the guard rejecting them was doing its job.
    "cylindrical_surface_count",
    "cylindrical_surfaces",
    # A shaft's OUTSIDE diameter. Declared here rather than smuggled in, per the contract
    # note above. Measured 2026-08-06: the Geneva's driven shaft carried three cylindrical
    # faces, every one is_internal=False, and reached the placer with no mating feature, so
    # every pose in that assembly was guessed and 9 of 16 pairs shared solid volume.
    "external_cylindrical_surfaces",
    "hole_count",
    "hole_probe_results",
    "holes",
    "scalar_measurements",
    "is_valid",
    "kind",
    "length_unit",
    "measurement_method_version",
    "minimum_wall_solid_id",
    "minimum_wall_thickness_coordinate_mm",
    "minimum_wall_thickness_mm",
    "oriented_bounding_box_mm",
    "solid_count",
    "solid_policy",
    "solids",
    "source_sha256",
    "source_size_bytes",
    "topology_duplicate_groups",
    "volume_mm3",
    "wall_thickness_evidence_complete",
    "wall_thickness_probes",
    "wall_thickness_scope",
    "wall_thickness_solid_summaries",
}
_REFERENCE_HOLE_PROBE_RESULT_KEYS = {
    "actual",
    "axial_tolerance_mm",
    "center_error_mm",
    "expected_center_mm",
    "expected_diameter_mm",
    "id",
    "matched",
}
_REFERENCE_WALL_SUMMARY_KEYS = {
    "coverage",
    "measurement_method_version",
    "minimum_wall_thickness_coordinate_mm",
    "minimum_wall_thickness_mm",
    "solid_id",
    "uncertainty_mm",
    "wall_thickness_coverage",
    "wall_thickness_evidence_complete",
    "wall_thickness_measurement_method_version",
    "wall_thickness_probes",
    "wall_thickness_scope",
    "wall_thickness_uncertainty_mm",
}
_REFERENCE_WALL_COVERAGE_KEYS = {
    "adequate",
    "bounded",
    "method",
    "sample_count",
}
_REFERENCE_WALL_DETAIL_COVERAGE_KEYS = {
    "adequate",
    "bounded",
    "coverage_fraction",
    "critical_zone_ids",
    "evaluated_sample_count",
    "maximum_sample_spacing_mm",
    "requested_sample_count",
    "required_coverage_fraction",
    "scope",
}
_REFERENCE_MEASURED_WALL_RECORD_KEYS = {
    "end_mm",
    "id",
    "normal",
    "point_mm",
    "source",
    "status",
    "thickness_mm",
}
_REFERENCE_UNMEASURED_WALL_RECORD_KEYS = {
    "error",
    "id",
    "normal",
    "point_mm",
    "source",
    "status",
}
_REFERENCE_COMPLETE_AUTOMATIC_WALL_SCOPES = {
    "complete_axis_aligned_box_face_centers",
    "complete_axis_aligned_z_prismatic_boundary_pairs",
}
_REFERENCE_AUTOMATIC_WALL_SCOPES = (
    _REFERENCE_COMPLETE_AUTOMATIC_WALL_SCOPES
    | {"incomplete_automatic_face_centers"}
)
_REFERENCE_MEASUREMENT_METHOD_VERSION = "occ-step-measurement/v2"
_REFERENCE_WALL_UNCERTAINTY_MM = 1e-7
_POSED_EXPORT_FACT_KEYS = {
    "bbox_mm",
    "center_of_mass_mm",
    "coordinate_convention",
    "is_valid",
    "length_unit",
    "obb_mm",
    "path",
    "pose",
    "reimport_verified",
    "sha256",
    "size_bytes",
    "solid_policy",
    "solid_count",
    "solids",
    "source_sha256",
    "source_size_bytes",
    "target_frame_id",
    "volume_mm3",
}
_INTERFERENCE_PAIR_KEYS = {
    "body_id_a",
    "body_id_b",
    "id_a",
    "id_b",
    "pose_a",
    "pose_b",
    "source_frame_id_a",
    "source_frame_id_b",
    "step_a",
    "step_b",
    "target_frame_id_a",
    "target_frame_id_b",
}
_INTERFERENCE_FACT_KEYS = {
    "bodies",
    "coordinate_convention",
    "interference",
    "kind",
    "length_unit",
    "solid_policy",
}
_INTERFERENCE_RECORD_KEYS = {
    "body_pair",
    "common_volume_mm3",
    "coordinate_convention",
    "length_unit",
    # The closest approach between the posed pair, or null when it could not be
    # measured. NULL IS NOT ZERO: zero means the parts touch, which is a legitimate
    # assembled condition, so an unmeasured gap must never read as a perfect fit.
    #
    # Carried because interference answers only "do these occupy the same space"
    # and is structurally blind to a fit that is too LOOSE -- a 35 mm bore on a
    # 30 mm shaft shares no volume at all. Measured on a real gearbox run, four gear
    # bores were invented independently of the shafts they mount on.
    "minimum_distance_mm",
    "pair",
    "solid_count_pair",
    "solid_ids_pair",
    "solid_policy",
    "source_sha256_pair",
}
_INTERFERENCE_BODY_FACT_KEYS = {
    "body_id",
    "component_id",
    "pose",
    "solid_count",
    "solid_policy",
    "solids",
    "source_frame_id",
    "source_sha256",
    "source_size_bytes",
    "target_frame_id",
}
_INTERFERENCE_SOLID_FACT_KEYS = {
    "coincident_duplicate",
    "duplicate_geometry_of",
    "geometry_fingerprint",
    "is_valid",
    "posed_bbox_mm",
    "posed_transform_matrix_3x4",
    "solid_id",
    "source_transform_matrix_3x4",
    "topology_ordinal",
    "topology_path",
    "volume_mm3",
}


class _RunnerInputError(ValueError):
    def __init__(self, error_type: str, message: str):
        self.error_type = error_type
        super().__init__(message)


@dataclass
class CadResult:
    # ok | canceled | exec_error | timeout | no_solid | protocol_error |
    # policy_error | containment_error
    status: str
    facts: dict[str, Any] = field(default_factory=dict)
    error_type: str | None = None
    error: str | None = None
    traceback: str | None = None
    containment_backend: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def _bounded_text(value: Any, limit: int = 4096) -> str:
    text = str(value or "")
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= limit:
        return text
    return encoded[-limit:].decode("utf-8", errors="replace")


def _bounded_geometry_number(value: Any, *, minimum: float) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    return minimum <= value <= 1e18


def _validate_json_value(value: Any, *, path: str = "config", depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise ValueError(f"{path} exceeds maximum nesting depth {MAX_JSON_DEPTH}")
    if value is None or isinstance(value, (str, int, bool)):
        if isinstance(value, str) and len(value.encode("utf-8")) > MAX_STRING_BYTES:
            raise ValueError(f"{path} string exceeds {MAX_STRING_BYTES} bytes")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path} must contain only finite numbers")
        return
    if isinstance(value, list):
        if len(value) > MAX_COLLECTION_ITEMS:
            raise ValueError(f"{path} exceeds {MAX_COLLECTION_ITEMS} items")
        for index, item in enumerate(value):
            _validate_json_value(item, path=f"{path}[{index}]", depth=depth + 1)
        return
    if isinstance(value, dict):
        if len(value) > MAX_COLLECTION_ITEMS:
            raise ValueError(f"{path} exceeds {MAX_COLLECTION_ITEMS} keys")
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path} keys must be strings")
            _validate_json_value(item, path=f"{path}.{key}", depth=depth + 1)
        return
    raise ValueError(f"{path} contains unsupported value type {type(value).__name__}")


def _validated_name(name: str) -> str:
    if not isinstance(name, str) or not _SAFE_NAME.fullmatch(name) or name in {".", ".."}:
        raise _RunnerInputError(
            "InvalidOutputName",
            "output name must be a basename of letters, digits, dot, underscore, or hyphen"
        )
    return name


def _validated_id(value: object, *, field: str, prefix: str | None = None) -> str:
    if (
        not isinstance(value, str)
        or not _SAFE_ID.fullmatch(value)
        or (prefix is not None and not value.startswith(prefix))
    ):
        suffix = f" beginning with {prefix!r}" if prefix is not None else ""
        raise _RunnerInputError(
            "InvalidReferenceBinding",
            f"{field} must be a bounded canonical identifier{suffix}",
        )
    return value


def _validated_pose(
    translation_mm: object,
    rotation_quat_wxyz: object,
    *,
    error_type: str = "InvalidReferencePose",
) -> dict[str, list[float]]:
    def vector(value: object, *, length: int, field: str) -> list[float]:
        if (
            not isinstance(value, (list, tuple))
            or len(value) != length
            or any(
                isinstance(item, bool)
                or not isinstance(item, (int, float))
                or not math.isfinite(item)
                for item in value
            )
        ):
            raise _RunnerInputError(
                error_type,
                f"{field} must contain exactly {length} finite numbers",
            )
        result = [float(item) for item in value]
        if any(abs(item) > 1_000_000.0 for item in result):
            raise _RunnerInputError(
                error_type, f"{field} exceeds the coordinate bound"
            )
        return result

    translation = vector(translation_mm, length=3, field="translation_mm")
    quaternion = vector(
        rotation_quat_wxyz, length=4, field="rotation_quat_wxyz"
    )
    norm = math.sqrt(sum(item * item for item in quaternion))
    if abs(norm - 1.0) > 1e-6:
        raise _RunnerInputError(
            error_type, "rotation_quat_wxyz must be a unit quaternion"
        )
    return {
        "translation_mm": translation,
        "rotation_quat_wxyz": quaternion,
    }


def _validated_reference_hole_probes(
    value: object,
) -> list[dict[str, Any]]:
    if value is None:
        return []
    if (
        not isinstance(value, list)
        or len(value) > MAX_REFERENCE_HOLE_PROBES
        or any(not isinstance(probe, dict) for probe in value)
    ):
        raise _RunnerInputError(
            "InvalidConfig",
            f"hole_probes must contain at most {MAX_REFERENCE_HOLE_PROBES} objects",
        )
    allowed = {
        "axis",
        "axial_tolerance_mm",
        "center_mm",
        "center_tolerance_mm",
        "diameter_mm",
        "diameter_tolerance_mm",
        "id",
    }
    normalized: list[dict[str, Any]] = []
    identifiers: set[str] = set()
    for index, probe in enumerate(value):
        if set(probe) - allowed or not {"center_mm", "diameter_mm"} <= set(probe):
            raise _RunnerInputError(
                "InvalidConfig", f"hole_probes[{index}] has an invalid shape"
            )
        identifier = _validated_id(
            probe.get("id", f"hole-probe-{index:04d}"),
            field=f"hole_probes[{index}].id",
        )
        if identifier in identifiers:
            raise _RunnerInputError(
                "InvalidConfig", "reference hole probe IDs must be unique"
            )
        identifiers.add(identifier)
        center = _validated_pose(
            probe["center_mm"],
            [1.0, 0.0, 0.0, 0.0],
            error_type="InvalidConfig",
        )["translation_mm"]
        diameter = probe["diameter_mm"]
        if (
            isinstance(diameter, bool)
            or not isinstance(diameter, (int, float))
            or not math.isfinite(diameter)
            or not 0.0 < diameter <= 2_000_000.0
        ):
            raise _RunnerInputError(
                "InvalidConfig",
                f"hole_probes[{index}].diameter_mm must be finite and positive",
            )
        center_tolerance = probe.get("center_tolerance_mm", 0.1)
        diameter_tolerance = probe.get("diameter_tolerance_mm", 0.1)
        axial_tolerance = probe.get("axial_tolerance_mm", center_tolerance)
        tolerances: dict[str, float] = {}
        for tolerance_field, raw in (
            ("center_tolerance_mm", center_tolerance),
            ("diameter_tolerance_mm", diameter_tolerance),
            ("axial_tolerance_mm", axial_tolerance),
        ):
            if (
                isinstance(raw, bool)
                or not isinstance(raw, (int, float))
                or not math.isfinite(raw)
                or not 0.0 <= raw <= 2_000_000.0
            ):
                raise _RunnerInputError(
                    "InvalidConfig",
                    f"hole_probes[{index}].{tolerance_field} must be finite and non-negative",
                )
            tolerances[tolerance_field] = float(raw)
        normalized_probe: dict[str, Any] = {
            "id": identifier,
            "center_mm": center,
            "diameter_mm": float(diameter),
            **tolerances,
        }
        if "axis" in probe:
            axis = _reference_measurement_vector(probe["axis"], unit=True)
            if axis is None:
                raise _RunnerInputError(
                    "InvalidConfig",
                    f"hole_probes[{index}].axis must be a finite unit vector",
                )
            normalized_probe["axis"] = axis
        normalized.append(normalized_probe)
    return normalized


def _validated_interference_pose(value: object, *, field: str) -> dict[str, list[float]]:
    if not isinstance(value, dict) or set(value) != {
        "translation_mm",
        "rotation_quat_wxyz",
    }:
        raise _RunnerInputError(
            "InvalidInterferencePose",
            f"{field} must explicitly name translation_mm and rotation_quat_wxyz",
        )
    pose = _validated_pose(
        value["translation_mm"],
        value["rotation_quat_wxyz"],
        error_type="InvalidInterferencePose",
    )
    return pose


def _stage_reference_step(
    source: str | Path,
    destination: Path,
    *,
    expected_sha256: str,
    expected_size_bytes: int,
) -> None:
    try:
        source_path = Path(source)
    except TypeError as exc:
        raise _RunnerInputError(
            "InvalidReferenceInput", "reference STEP path must be a filesystem path"
        ) from exc
    if source_path.is_symlink():
        raise _RunnerInputError(
            "InvalidReferenceInput", "reference STEP must not be a symlink"
        )
    if source_path.suffix.lower() not in {".step", ".stp"}:
        raise _RunnerInputError(
            "InvalidReferenceInput", "reference geometry must use .step or .stp"
        )
    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(source_path, flags)
    except OSError as exc:
        raise _RunnerInputError(
            "InvalidReferenceInput", f"reference STEP cannot be opened: {source_path}"
        ) from exc

    digest = hashlib.sha256()
    copied = 0
    header = bytearray()
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise _RunnerInputError(
                "InvalidReferenceInput", "reference STEP must be a regular file"
            )
        if before.st_size != expected_size_bytes:
            raise _RunnerInputError(
                "ReferenceSizeMismatch",
                "reference STEP byte size does not match canonical provenance",
            )
        if before.st_size <= 0 or before.st_size > MAX_REFERENCE_STEP_BYTES:
            raise _RunnerInputError(
                "InvalidReferenceInput",
                f"reference STEP must be 1..{MAX_REFERENCE_STEP_BYTES} bytes",
            )
        with destination.open("xb") as staged:
            while True:
                chunk = os.read(descriptor, 1024 * 1024)
                if not chunk:
                    break
                copied += len(chunk)
                if copied > MAX_REFERENCE_STEP_BYTES:
                    raise _RunnerInputError(
                        "InvalidReferenceInput",
                        f"reference STEP exceeds {MAX_REFERENCE_STEP_BYTES} bytes",
                    )
                if len(header) < 4096:
                    header.extend(chunk[: 4096 - len(header)])
                digest.update(chunk)
                staged.write(chunk)
            staged.flush()
            os.fsync(staged.fileno())
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)

    if copied != expected_size_bytes or before.st_size != after.st_size:
        raise _RunnerInputError(
            "ReferenceSizeMismatch",
            "reference STEP changed while it was being staged",
        )
    if digest.hexdigest() != expected_sha256:
        raise _RunnerInputError(
            "ReferenceHashMismatch",
            "reference STEP SHA-256 does not match canonical provenance",
        )
    if b"ISO-10303-21;" not in bytes(header):
        raise _RunnerInputError(
            "InvalidReferenceInput", "reference STEP lacks the ISO-10303-21 header"
        )


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _hash_regular_file_no_follow(path: Path) -> tuple[str, int]:
    """Hash one exact regular-file inode without following a replaced symlink."""

    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    digest = hashlib.sha256()
    size = 0
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise OSError("posed reference export is not a regular file")
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
        after = os.fstat(descriptor)
        at_path = os.stat(path, follow_symlinks=False)
    finally:
        os.close(descriptor)
    if (
        not stat.S_ISREG(at_path.st_mode)
        or (before.st_dev, before.st_ino, before.st_size)
        != (after.st_dev, after.st_ino, after.st_size)
        or (before.st_dev, before.st_ino, before.st_size)
        != (at_path.st_dev, at_path.st_ino, at_path.st_size)
        or size != before.st_size
    ):
        raise OSError("posed reference export changed while it was hashed")
    return digest.hexdigest(), size


def _stage_interference_step(source: str | Path, destination: Path) -> tuple[str, int]:
    """Freeze one admitted STEP body and return provenance for those exact bytes."""

    source_path = _regular_file(
        source,
        suffixes={".step", ".stp"},
        error_type="InvalidStepInput",
    )
    source_sha256, source_size = _hash_file(source_path)
    _stage_reference_step(
        source_path,
        destination,
        expected_sha256=source_sha256,
        expected_size_bytes=source_size,
    )
    return source_sha256, source_size


def _prepare_reference_export_path(path: str | Path | None) -> Path | None:
    if path is None:
        return None
    try:
        candidate = Path(path)
    except TypeError as exc:
        raise _RunnerInputError(
            "InvalidOutputPath", "posed reference output must be a filesystem path"
        ) from exc
    _validated_name(candidate.name)
    if candidate.suffix.lower() != ".step":
        raise _RunnerInputError(
            "InvalidOutputPath", "posed reference output must use the .step suffix"
        )
    if candidate.exists() or candidate.is_symlink():
        raise _RunnerInputError(
            "InvalidOutputPath", "posed reference output path must not pre-exist"
        )
    if candidate.parent.is_symlink():
        raise _RunnerInputError(
            "InvalidOutputPath", "posed reference output parent must not be a symlink"
        )
    try:
        parent = candidate.parent.resolve(strict=True)
    except OSError as exc:
        raise _RunnerInputError(
            "InvalidOutputPath", "posed reference output parent is missing"
        ) from exc
    if not parent.is_dir():
        raise _RunnerInputError(
            "InvalidOutputPath", "posed reference output parent is not a directory"
        )
    lexical_parent = Path(os.path.abspath(candidate.parent))
    if lexical_parent != parent:
        raise _RunnerInputError(
            "InvalidOutputPath",
            "posed reference output path must not traverse or alias symlinked directories",
        )
    return parent / candidate.name


def _discard_failed_reference_export(path: Path | None) -> None:
    if path is None:
        return
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
    except OSError:
        pass


def _regular_file(
    path: str | Path,
    *,
    suffixes: set[str] | None = None,
    error_type: str = "InvalidInputPath",
) -> Path:
    try:
        candidate = Path(path)
    except TypeError as exc:
        raise _RunnerInputError(error_type, "input path must be a filesystem path") from exc
    if candidate.is_symlink():
        raise _RunnerInputError(
            error_type, f"input path must not be a symlink: {candidate}"
        )
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise _RunnerInputError(error_type, f"input file is missing: {candidate}") from exc
    if not resolved.is_file():
        raise _RunnerInputError(
            error_type, f"input path is not a regular file: {candidate}"
        )
    if suffixes is not None and resolved.suffix.lower() not in suffixes:
        raise _RunnerInputError(
            error_type,
            f"input file {resolved.name!r} must use one of {sorted(suffixes)!r}"
        )
    return resolved


def _prepare_out_dir(path: str | Path) -> Path:
    candidate = Path(path)
    if candidate.is_symlink():
        raise _RunnerInputError("InvalidOutputPath", "output directory must not be a symlink")
    candidate.mkdir(parents=True, exist_ok=True)
    resolved = candidate.resolve(strict=True)
    if not resolved.is_dir():
        raise _RunnerInputError("InvalidOutputPath", "output path is not a directory")
    return resolved


def _write_config(directory: Path, payload: dict[str, Any]) -> Path:
    _validate_json_value(payload)
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    if len(encoded) > MAX_CONFIG_BYTES:
        raise ValueError(
            f"CAD configuration is {len(encoded)} bytes; limit is {MAX_CONFIG_BYTES}"
        )
    path = directory / "config.json"
    with path.open("wb") as file:
        file.write(encoded)
        file.flush()
        os.fsync(file.fileno())
    return path


def _decode_protocol(process: ContainedProcessResult) -> CadResult:
    backend = process.backend
    if process.canceled:
        return CadResult(
            status="canceled",
            error_type="Canceled",
            error="contained CAD process was canceled",
            containment_backend=backend,
        )
    if process.timed_out:
        detail = resource_limit_diagnostic(process)
        return CadResult(
            status="timeout",
            error_type="WallTimeout",
            error=detail or "contained CAD process exceeded its wall-clock deadline",
            containment_backend=backend,
        )
    output_size = len(process.stdout.encode("utf-8")) + len(
        process.stderr.encode("utf-8")
    )
    if process.output_truncated or output_size > DEFAULT_LIMITS.output_bytes:
        return CadResult(
            status="protocol_error",
            error_type="OutputTooLarge",
            error=_bounded_text(
                f"driver output exceeded {DEFAULT_LIMITS.output_bytes} bytes"
            ),
            containment_backend=backend,
        )
    if process.resource_limit_exceeded in {"cpu", "memory"}:
        kind = process.resource_limit_exceeded
        detail = resource_limit_diagnostic(process)
        assert detail is not None
        return CadResult(
            status="exec_error",
            error_type=(
                "CpuLimitExceeded" if kind == "cpu" else "MemoryLimitExceeded"
            ),
            error=_bounded_text(detail),
            containment_backend=backend,
        )
    if process.returncode != 0:
        if process.returncode == CONTAINMENT_SETUP_EXIT:
            return CadResult(
                status="containment_error",
                error_type="ContainmentSetupError",
                error=_bounded_text(process.stderr or "containment setup failed"),
                containment_backend=backend,
            )
        error_type = (
            f"ProcessSignal{-process.returncode}"
            if process.returncode < 0
            else f"ProcessExit{process.returncode}"
        )
        return CadResult(
            status="exec_error",
            error_type=error_type,
            error=_bounded_text(
                f"contained driver exited with status {process.returncode}; "
                f"stderr: {process.stderr}"
            ),
            containment_backend=backend,
        )
    stdout = process.stdout.strip()
    if not stdout:
        return CadResult(
            status="protocol_error",
            error_type="EmptyOutput",
            error=_bounded_text(f"no driver output; stderr: {process.stderr}"),
            containment_backend=backend,
        )
    try:
        payload = json.loads(
            stdout,
            parse_constant=lambda value: (_ for _ in ()).throw(
                ValueError(f"non-standard JSON constant {value}")
            ),
        )
    except (json.JSONDecodeError, RecursionError, ValueError):
        return CadResult(
            status="protocol_error",
            error_type="BadJSON",
            error=_bounded_text(stdout),
            containment_backend=backend,
        )
    if not isinstance(payload, dict):
        return CadResult(
            status="protocol_error",
            error_type="InvalidPayload",
            error=_bounded_text("driver payload must be a JSON object"),
            containment_backend=backend,
        )
    status = payload.get("status")
    if status == "error":
        if (
            payload.get("error_type") is not None
            and not isinstance(payload.get("error_type"), str)
        ) or not isinstance(payload.get("error"), str) or (
            payload.get("traceback") is not None
            and not isinstance(payload.get("traceback"), str)
        ):
            return CadResult(
                status="protocol_error",
                error_type="InvalidPayload",
                error="driver error payload fields must be strings",
                containment_backend=backend,
            )
        return CadResult(
            status="exec_error",
            error_type=_bounded_text(payload.get("error_type") or "DriverError", 256),
            error=_bounded_text(payload.get("error") or "driver reported an error"),
            traceback=_bounded_text(payload.get("traceback"), 4096),
            containment_backend=backend,
        )
    if status != "ok" or not isinstance(payload.get("facts"), dict):
        return CadResult(
            status="protocol_error",
            error_type="InvalidPayload",
            error=_bounded_text("driver payload requires status='ok' and object facts"),
            containment_backend=backend,
        )
    return CadResult(
        status="ok",
        facts=payload["facts"],
        containment_backend=backend,
    )


def _policy_failure(exc: Exception) -> CadResult:
    if isinstance(exc, SourcePolicyError):
        error_type = exc.code
    elif isinstance(exc, _RunnerInputError):
        error_type = exc.error_type
    else:
        error_type = "InvalidConfig"
    return CadResult(
        status="policy_error",
        error_type=error_type,
        error=_bounded_text(exc),
    )


def _verify_part_exports(result: CadResult, out_dir: Path, safe_name: str) -> CadResult:
    if not result.ok:
        return result
    facts = result.facts
    solid_count = facts.get("solid_count")
    volume = facts.get("volume_mm3")
    if (
        isinstance(solid_count, bool)
        or not isinstance(solid_count, int)
        or not _bounded_geometry_number(volume, minimum=0.0)
        or facts.get("is_valid") is not True
    ):
        return CadResult(
            status="protocol_error",
            error_type="InvalidFacts",
            error="solid_count, finite volume_mm3, and is_valid=true are required",
            containment_backend=result.containment_backend,
        )
    if solid_count < 1 or volume <= 0:
        return CadResult(
            status="no_solid",
            facts=facts,
            error="script produced no solid material",
            containment_backend=result.containment_backend,
        )
    exports = facts.get("exports")
    if not isinstance(exports, dict):
        return CadResult(
            status="protocol_error",
            error_type="InvalidExports",
            error="driver facts omit the exports object",
            containment_backend=result.containment_backend,
        )
    root = out_dir.resolve()
    for kind, suffix in (("step", ".step"), ("stl", ".stl")):
        raw_path = exports.get(kind)
        if not isinstance(raw_path, str):
            return CadResult(
                status="protocol_error",
                error_type="InvalidExports",
                error=f"driver facts omit required {kind} export",
                containment_backend=result.containment_backend,
            )
        path = Path(raw_path)
        if path.is_symlink():
            return CadResult(
                status="protocol_error",
                error_type="InvalidExports",
                error=f"{kind} export must not be a symlink",
                containment_backend=result.containment_backend,
            )
        try:
            resolved = path.resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, ValueError):
            return CadResult(
                status="protocol_error",
                error_type="InvalidExports",
                error=f"{kind} export is missing or outside the output directory",
                containment_backend=result.containment_backend,
            )
        expected = (root / f"{safe_name}{suffix}").resolve()
        if (
            resolved != expected
            or not resolved.is_file()
            or resolved.suffix.lower() != suffix
            or resolved.stat().st_size <= 0
            or resolved.stat().st_size > MAX_GENERATED_ARTIFACT_BYTES
        ):
            return CadResult(
                status="protocol_error",
                error_type="InvalidExports",
                error=f"{kind} export is not a regular {suffix} file",
                containment_backend=result.containment_backend,
            )
    return result


def _retain_part_exports(
    result: CadResult,
    staged_dir: Path,
    out_dir: Path,
    safe_name: str,
) -> CadResult:
    """Copy validated sandbox-private exports into the caller output root."""

    if not result.ok:
        return result
    exports = result.facts["exports"]
    kinds = [("step", ".step"), ("stl", ".stl")]
    if "glb" in exports:
        kinds.append(("glb", ".glb"))
    created: list[Path] = []
    retained_exports = dict(exports)
    try:
        for kind, suffix in kinds:
            source = Path(exports[kind])
            resolved = source.resolve(strict=True)
            if (
                source.is_symlink()
                or not resolved.is_file()
                or resolved != staged_dir / f"{safe_name}{suffix}"
                or resolved.stat().st_size <= 0
                or resolved.stat().st_size > MAX_GENERATED_ARTIFACT_BYTES
            ):
                raise OSError(f"invalid staged {kind} export")
            destination = out_dir / f"{safe_name}{suffix}"
            with resolved.open("rb") as input_file, destination.open("xb") as output_file:
                created.append(destination)
                shutil.copyfileobj(input_file, output_file)
            retained_exports[kind] = str(destination)
    except (KeyError, OSError, TypeError) as exc:
        for path in created:
            path.unlink(missing_ok=True)
        return CadResult(
            status="protocol_error",
            error_type="ArtifactRetentionError",
            error=_bounded_text(f"could not retain contained CAD exports: {exc}"),
            containment_backend=result.containment_backend,
        )

    retained_facts = dict(result.facts)
    retained_facts["exports"] = retained_exports
    retained = CadResult(
        status=result.status,
        facts=retained_facts,
        error_type=result.error_type,
        error=result.error,
        traceback=result.traceback,
        containment_backend=result.containment_backend,
    )
    return _verify_part_exports(retained, out_dir, safe_name)


def _valid_reference_bounds(value: object) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == {"min", "max"}
        and all(
            isinstance(vector, list)
            and len(vector) == 3
            and all(
                _bounded_geometry_number(component, minimum=-1_000_000.0)
                and component <= 1_000_000.0
                for component in vector
            )
            for vector in (value.get("min"), value.get("max"))
        )
        and all(value["min"][axis] < value["max"][axis] for axis in range(3))
    )


def _valid_reference_obb(value: object) -> bool:
    if not isinstance(value, dict) or set(value) != {
        "axes",
        "center_mm",
        "method",
        "method_version",
        "size_mm",
        "uncertainty_mm",
    }:
        return False
    vectors = [value.get("center_mm"), *value.get("axes", [])]
    return (
        isinstance(value.get("axes"), list)
        and len(value["axes"]) == 3
        and all(
            isinstance(vector, list)
            and len(vector) == 3
            and all(_bounded_geometry_number(component, minimum=-1_000_000.0) for component in vector)
            for vector in vectors
        )
        and isinstance(value.get("size_mm"), list)
        and len(value["size_mm"]) == 3
        and all(
            _bounded_geometry_number(component, minimum=0.0) and component > 0.0
            for component in value["size_mm"]
        )
        and _bounded_geometry_number(value.get("uncertainty_mm"), minimum=0.0)
        and isinstance(value.get("method"), str)
        and bool(value["method"])
        and isinstance(value.get("method_version"), str)
        and bool(value["method_version"])
    )


def _valid_reference_solids(
    solids: object, *, count: int, requested_body_id: str
) -> bool:
    expected_keys = {
        "bbox_mm",
        "body_id",
        "center_of_mass_mm",
        "is_valid",
        "solid_id",
        "source_transform_matrix_3x4",
        "topology_ordinal",
        "volume_mm3",
    }
    if not isinstance(solids, list) or len(solids) != count:
        return False
    solid_ids: set[str] = set()
    body_ids: set[str] = set()
    for index, solid in enumerate(solids):
        if not isinstance(solid, dict) or set(solid) != expected_keys:
            return False
        solid_id = solid.get("solid_id")
        body_id = solid.get("body_id")
        transform = solid.get("source_transform_matrix_3x4")
        center = solid.get("center_of_mass_mm")
        if (
            not isinstance(solid_id, str)
            or not _SAFE_ID.fullmatch(solid_id)
            or solid_id in solid_ids
            or not isinstance(body_id, str)
            or body_id != f"{requested_body_id}:member:{index}"
            or body_id in body_ids
            or solid.get("topology_ordinal") != index
            or solid.get("is_valid") is not True
            or not _bounded_geometry_number(solid.get("volume_mm3"), minimum=0.0)
            or solid["volume_mm3"] <= 0.0
            or not _valid_reference_bounds(solid.get("bbox_mm"))
            or not isinstance(center, list)
            or len(center) != 3
            or any(
                not _bounded_geometry_number(value, minimum=-1_000_000.0)
                or value > 1_000_000.0
                for value in center
            )
            or not isinstance(transform, list)
            or len(transform) != 3
            or any(
                not isinstance(row, list)
                or len(row) != 4
                or any(
                    not _bounded_geometry_number(value, minimum=-1_000_000.0)
                    or value > 1_000_000.0
                    for value in row
                )
                for row in transform
            )
        ):
            return False
        solid_ids.add(solid_id)
        body_ids.add(body_id)
    return True


def _reference_measurement_vector(value: object, *, unit: bool = False) -> list[float] | None:
    if (
        not isinstance(value, list)
        or len(value) != 3
        or any(
            isinstance(component, bool)
            or not isinstance(component, (int, float))
            or not math.isfinite(component)
            or abs(component) > 1_000_000.0
            for component in value
        )
    ):
        return None
    vector = [float(component) for component in value]
    if unit and not math.isclose(
        math.sqrt(sum(component * component for component in vector)),
        1.0,
        rel_tol=1e-9,
        abs_tol=1e-7,
    ):
        return None
    return vector


def _reference_measurement_bbox(value: object) -> dict[str, float] | None:
    keys = {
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
    if not isinstance(value, dict) or set(value) != keys:
        return None
    normalized: dict[str, float] = {}
    for key in keys:
        component = value[key]
        if (
            isinstance(component, bool)
            or not isinstance(component, (int, float))
            or not math.isfinite(component)
            or abs(component) > 2_000_000.0
        ):
            return None
        normalized[key] = float(component)
    for axis in "xyz":
        minimum = normalized[f"{axis}_min"]
        maximum = normalized[f"{axis}_max"]
        size = normalized[f"{axis}_size"]
        if minimum >= maximum or size <= 0.0 or not math.isclose(
            size,
            maximum - minimum,
            rel_tol=1e-9,
            abs_tol=1e-7,
        ):
            return None
    return normalized


def _reference_measurement_error(
    measurement: object,
    *,
    expected_hole_probes: list[dict[str, Any]],
    reference_facts: dict[str, Any],
    posed_export: dict[str, Any],
) -> str | None:
    """Strictly admit hash-bound measurements returned by the contained driver."""

    try:
        _validate_json_value(measurement, path="reference measured_geometry")
    except ValueError as exc:
        return str(exc)
    if not isinstance(measurement, dict) or set(measurement) != {"status", "facts"}:
        return "reference measured_geometry has an invalid result shape"
    if measurement.get("status") != "ok" or not isinstance(
        measurement.get("facts"), dict
    ):
        return "reference measured_geometry did not report successful facts"
    facts = measurement["facts"]
    if set(facts) != _REFERENCE_MEASUREMENT_FACT_KEYS:
        return "reference measured_geometry facts have missing or unexpected fields"
    if (
        facts.get("kind") != "verified_step_measurements"
        or facts.get("length_unit") != "mm"
        or facts.get("coordinate_convention") != "right-handed-z-up"
        or facts.get("measurement_method_version")
        != _REFERENCE_MEASUREMENT_METHOD_VERSION
        or facts.get("source_sha256") != posed_export["sha256"]
        or facts.get("source_size_bytes") != posed_export["size_bytes"]
        or facts.get("solid_policy") != "all_relevant_solids"
        or facts.get("is_valid") is not True
    ):
        return "reference measured_geometry provenance or convention is invalid"

    solid_count = facts.get("solid_count")
    volume = facts.get("volume_mm3")
    solids = facts.get("solids")
    if (
        isinstance(solid_count, bool)
        or not isinstance(solid_count, int)
        or solid_count < 1
        or not isinstance(solids, list)
        or len(solids) != solid_count
        or not _bounded_geometry_number(volume, minimum=0.0)
        or volume <= 0.0
        or solid_count != reference_facts["solid_count"]
        or not math.isclose(
            float(volume),
            float(reference_facts["volume_mm3"]),
            rel_tol=1e-9,
            abs_tol=1e-7,
        )
    ):
        return "reference measured_geometry solid summary is invalid"

    measurement_bbox = _reference_measurement_bbox(facts.get("bounding_box_mm"))
    measurement_center = _reference_measurement_vector(
        facts.get("center_of_mass_mm")
    )
    reference_bbox = reference_facts["bbox_mm"]
    reference_center = reference_facts["center_of_mass_mm"]
    if measurement_bbox is None or measurement_center is None:
        return "reference measured_geometry bounds are invalid"
    expected_bbox_values = {
        "x_min": reference_bbox["min"][0],
        "y_min": reference_bbox["min"][1],
        "z_min": reference_bbox["min"][2],
        "x_max": reference_bbox["max"][0],
        "y_max": reference_bbox["max"][1],
        "z_max": reference_bbox["max"][2],
    }
    if any(
        not math.isclose(
            measurement_bbox[key],
            float(expected),
            rel_tol=1e-9,
            abs_tol=1e-7,
        )
        for key, expected in expected_bbox_values.items()
    ) or any(
        not math.isclose(actual, float(expected), rel_tol=1e-9, abs_tol=1e-7)
        for actual, expected in zip(
            measurement_center,
            reference_center,
            strict=True,
        )
    ):
        return "reference measured_geometry does not match the posed export"

    solid_ids: set[str] = set()
    for solid in solids:
        if not isinstance(solid, dict):
            return "reference measured_geometry contains a malformed solid record"
        solid_id = solid.get("solid_id")
        solid_volume = solid.get("volume_mm3")
        if (
            not isinstance(solid_id, str)
            or not _SAFE_ID.fullmatch(solid_id)
            or solid_id in solid_ids
            or solid.get("artifact_sha256") != posed_export["sha256"]
            or solid.get("is_valid") is not True
            or not _bounded_geometry_number(solid_volume, minimum=0.0)
            or solid_volume <= 0.0
        ):
            return "reference measured_geometry solid identity is invalid"
        solid_ids.add(solid_id)

    holes = facts.get("holes")
    probe_results = facts.get("hole_probe_results")
    if (
        not isinstance(holes, list)
        or len(holes) > MAX_COLLECTION_ITEMS
        or not isinstance(probe_results, list)
        or len(probe_results) != len(expected_hole_probes)
    ):
        return "reference measured_geometry hole evidence is incomplete"
    for hole in holes:
        if not isinstance(hole, dict):
            return "reference measured_geometry contains a malformed hole"
        if not {
            "artifact_sha256",
            "axis",
            "center_mm",
            "circumferential_coverage_complete",
            "diameter_mm",
            "face_index",
            "face_indices",
            "feature_kind",
            "is_internal",
            "length_mm",
            "openness",
            "solid_id",
            "through",
            "topology_refs",
        } <= set(hole):
            return "reference measured_geometry hole fields are incomplete"
        axis = _reference_measurement_vector(hole.get("axis"), unit=True)
        center = _reference_measurement_vector(hole.get("center_mm"))
        face_index = hole.get("face_index")
        face_indices = hole.get("face_indices")
        topology_refs = hole.get("topology_refs")
        openness = hole.get("openness")
        if (
            hole.get("artifact_sha256") != posed_export["sha256"]
            or hole.get("solid_id") not in solid_ids
            or axis is None
            or center is None
            or not _bounded_geometry_number(hole.get("diameter_mm"), minimum=0.0)
            or hole["diameter_mm"] <= 0.0
            or not _bounded_geometry_number(hole.get("length_mm"), minimum=0.0)
            or hole["length_mm"] <= 0.0
            or not isinstance(face_index, int)
            or isinstance(face_index, bool)
            or face_index < 0
            or not isinstance(face_indices, list)
            or not face_indices
            or any(
                isinstance(index, bool) or not isinstance(index, int) or index < 0
                for index in face_indices
            )
            or len(set(face_indices)) != len(face_indices)
            or face_index not in face_indices
            or not isinstance(topology_refs, list)
            or not topology_refs
        ):
            return "reference measured_geometry hole geometry is invalid"
        referenced_faces: set[int] = set()
        for reference in topology_refs:
            if (
                not isinstance(reference, dict)
                or set(reference) != {"index", "kind", "solid_id"}
                or reference.get("kind") != "face"
                or reference.get("solid_id") != hole["solid_id"]
                or isinstance(reference.get("index"), bool)
                or not isinstance(reference.get("index"), int)
                or reference["index"] < 0
            ):
                return "reference measured_geometry hole topology is invalid"
            referenced_faces.add(reference["index"])
        if referenced_faces != set(face_indices):
            return "reference measured_geometry hole face links are inconsistent"
        if not isinstance(openness, dict) or set(openness) != {
            "classification_offset_mm",
            "end_points_mm",
            "negative_axis_end",
            "positive_axis_end",
        }:
            return "reference measured_geometry hole openness is malformed"
        endpoints = openness.get("end_points_mm")
        if (
            not _bounded_geometry_number(
                openness.get("classification_offset_mm"), minimum=0.0
            )
            or openness["classification_offset_mm"] <= 0.0
            or openness.get("negative_axis_end")
            not in {"open", "closed_by_material"}
            or openness.get("positive_axis_end")
            not in {"open", "closed_by_material"}
            or not isinstance(endpoints, list)
            or len(endpoints) != 2
        ):
            return "reference measured_geometry hole openness is invalid"
        endpoint_vectors = [
            _reference_measurement_vector(endpoint) for endpoint in endpoints
        ]
        if any(endpoint is None for endpoint in endpoint_vectors):
            return "reference measured_geometry hole endpoints are invalid"
        negative, positive = endpoint_vectors
        assert negative is not None and positive is not None
        span = [right - left for left, right in zip(negative, positive, strict=True)]
        axial_span = sum(component * direction for component, direction in zip(span, axis, strict=True))
        radial_span = [
            component - axial_span * direction
            for component, direction in zip(span, axis, strict=True)
        ]
        midpoint = [
            (left + right) / 2.0 for left, right in zip(negative, positive, strict=True)
        ]
        if (
            not math.isclose(
                abs(axial_span),
                float(hole["length_mm"]),
                rel_tol=1e-9,
                abs_tol=1e-7,
            )
            or math.sqrt(sum(component * component for component in radial_span)) > 1e-7
            or any(
                not math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-7)
                for actual, expected in zip(midpoint, center, strict=True)
            )
        ):
            return "reference measured_geometry hole endpoints are inconsistent"
        if hole.get("through") is True:
            if (
                hole.get("feature_kind") != "through_hole"
                or hole.get("circumferential_coverage_complete") is not True
                or openness.get("negative_axis_end") != "open"
                or openness.get("positive_axis_end") != "open"
            ):
                return "reference measured_geometry through-hole claim is inconsistent"
        elif not isinstance(hole.get("through"), bool):
            return "reference measured_geometry hole through flag is invalid"

    matched_holes: set[tuple[str, int]] = set()
    matched_actuals: list[dict[str, Any]] = []
    for index, (probe_result, expected_probe) in enumerate(
        zip(probe_results, expected_hole_probes, strict=True)
    ):
        if (
            not isinstance(probe_result, dict)
            or set(probe_result) != _REFERENCE_HOLE_PROBE_RESULT_KEYS
            or probe_result.get("id") != expected_probe["id"]
            or probe_result.get("expected_center_mm") != expected_probe["center_mm"]
            or probe_result.get("expected_diameter_mm")
            != expected_probe["diameter_mm"]
            or probe_result.get("axial_tolerance_mm")
            != expected_probe["axial_tolerance_mm"]
            or not isinstance(probe_result.get("matched"), bool)
        ):
            return f"reference measured_geometry probe {index} is not request-owned"
        actual = probe_result.get("actual")
        center_error = probe_result.get("center_error_mm")
        if actual is None:
            if center_error is not None or probe_result["matched"]:
                return f"reference measured_geometry probe {index} has invalid null evidence"
            continue
        if not isinstance(actual, dict) or actual not in holes:
            return f"reference measured_geometry probe {index} cites an unknown hole"
        actual_center = _reference_measurement_vector(actual.get("center_mm"))
        actual_axis = _reference_measurement_vector(actual.get("axis"), unit=True)
        if (
            actual_center is None
            or actual_axis is None
            or not _bounded_geometry_number(center_error, minimum=0.0)
        ):
            return f"reference measured_geometry probe {index} geometry is invalid"
        delta = [
            float(expected) - actual_value
            for expected, actual_value in zip(
                expected_probe["center_mm"],
                actual_center,
                strict=True,
            )
        ]
        axial_offset = sum(
            component * axis
            for component, axis in zip(delta, actual_axis, strict=True)
        )
        radial_error = math.sqrt(
            sum(
                (component - axial_offset * axis) ** 2
                for component, axis in zip(delta, actual_axis, strict=True)
            )
        )
        if not math.isclose(
            float(center_error), radial_error, rel_tol=1e-9, abs_tol=1e-7
        ):
            return f"reference measured_geometry probe {index} error is inconsistent"
        if probe_result["matched"]:
            expected_axis = expected_probe.get("axis")
            axis_matches = expected_axis is None or abs(
                sum(
                    float(left) * right
                    for left, right in zip(expected_axis, actual_axis, strict=True)
                )
            ) >= 1.0 - 1e-6
            actual_diameter = actual.get("diameter_mm")
            actual_length = actual.get("length_mm")
            if (
                actual.get("is_internal") is not True
                or actual.get("through") is not True
                or actual.get("circumferential_coverage_complete") is not True
                or not axis_matches
                or radial_error > expected_probe["center_tolerance_mm"] + 1e-7
                or abs(float(actual_diameter) - expected_probe["diameter_mm"])
                > expected_probe["diameter_tolerance_mm"] + 1e-7
                or max(0.0, abs(axial_offset) - float(actual_length) / 2.0)
                > expected_probe["axial_tolerance_mm"] + 1e-7
            ):
                return f"reference measured_geometry probe {index} falsely claims a match"
            face_index = actual.get("face_index")
            if not isinstance(face_index, int):
                return f"reference measured_geometry probe {index} lacks a face identity"
            identity = (actual["solid_id"], face_index)
            if identity in matched_holes:
                return "reference measured_geometry reuses one hole for multiple probes"
            matched_holes.add(identity)
            matched_actuals.append(actual)

    wall_scope = facts.get("wall_thickness_scope")
    wall_complete = facts.get("wall_thickness_evidence_complete")
    wall_records = facts.get("wall_thickness_probes")
    wall_summaries = facts.get("wall_thickness_solid_summaries")
    if (
        not isinstance(wall_scope, str)
        or not isinstance(wall_complete, bool)
        or not isinstance(wall_records, list)
        or len(wall_records) > MAX_COLLECTION_ITEMS
        or not isinstance(wall_summaries, list)
        or len(wall_summaries) != solid_count
    ):
        return "reference measured_geometry wall evidence is malformed"

    expected_solid_ids = [solid["solid_id"] for solid in solids]
    expected_flat_records: list[dict[str, Any]] = []
    summary_minima: list[tuple[float, list[float], str]] = []
    summary_completeness: list[bool] = []
    prismatic_face_pairs_by_solid: dict[str, set[frozenset[int]]] = {}
    for summary_index, (summary, expected_solid_id) in enumerate(
        zip(wall_summaries, expected_solid_ids, strict=True)
    ):
        if (
            not isinstance(summary, dict)
            or set(summary) != _REFERENCE_WALL_SUMMARY_KEYS
            or summary.get("solid_id") != expected_solid_id
        ):
            return (
                "reference measured_geometry requires exactly one ordered wall "
                "summary per solid"
            )
        summary_scope = summary.get("wall_thickness_scope")
        summary_complete = summary.get("wall_thickness_evidence_complete")
        summary_records = summary.get("wall_thickness_probes")
        coverage = summary.get("coverage")
        detailed_coverage = summary.get("wall_thickness_coverage")
        if (
            not isinstance(summary_scope, str)
            or summary_scope not in _REFERENCE_AUTOMATIC_WALL_SCOPES
            or not isinstance(summary_complete, bool)
            or summary_complete
            != (summary_scope in _REFERENCE_COMPLETE_AUTOMATIC_WALL_SCOPES)
            or not isinstance(summary_records, list)
            or len(summary_records) > MAX_COLLECTION_ITEMS
            or not isinstance(coverage, dict)
            or set(coverage) != _REFERENCE_WALL_COVERAGE_KEYS
            or not isinstance(detailed_coverage, dict)
            or set(detailed_coverage) != _REFERENCE_WALL_DETAIL_COVERAGE_KEYS
        ):
            return (
                f"reference measured_geometry wall summary {summary_index} "
                "has an invalid automatic scope or shape"
            )

        uncertainty = summary.get("uncertainty_mm")
        wall_uncertainty = summary.get("wall_thickness_uncertainty_mm")
        if (
            summary.get("measurement_method_version")
            != _REFERENCE_MEASUREMENT_METHOD_VERSION
            or summary.get("wall_thickness_measurement_method_version")
            != _REFERENCE_MEASUREMENT_METHOD_VERSION
            or not _bounded_geometry_number(uncertainty, minimum=0.0)
            or not _bounded_geometry_number(wall_uncertainty, minimum=0.0)
            or not math.isclose(
                float(uncertainty),
                _REFERENCE_WALL_UNCERTAINTY_MM,
                rel_tol=0.0,
                abs_tol=1e-15,
            )
            or not math.isclose(
                float(wall_uncertainty),
                _REFERENCE_WALL_UNCERTAINTY_MM,
                rel_tol=0.0,
                abs_tol=1e-15,
            )
        ):
            return (
                f"reference measured_geometry wall summary {summary_index} "
                "has invalid method or uncertainty"
            )

        measured_summary_records: list[tuple[float, list[float], str]] = []
        record_ids: set[str] = set()
        for record_index, record in enumerate(summary_records):
            if not isinstance(record, dict):
                return (
                    f"reference measured_geometry wall summary {summary_index} "
                    f"record {record_index} is malformed"
                )
            status = record.get("status")
            expected_record_keys = (
                _REFERENCE_MEASURED_WALL_RECORD_KEYS
                if status == "measured"
                else _REFERENCE_UNMEASURED_WALL_RECORD_KEYS
                if status == "not_evaluable"
                else set()
            )
            identifier = record.get("id")
            expected_source = (
                "automatic_brep_boundary_pair"
                if summary_scope
                == "complete_axis_aligned_z_prismatic_boundary_pairs"
                else "automatic_face_normal"
            )
            if (
                set(record) != expected_record_keys
                or not isinstance(identifier, str)
                or identifier in record_ids
                or record.get("source") != expected_source
            ):
                return (
                    f"reference measured_geometry wall summary {summary_index} "
                    f"record {record_index} is invalid"
                )
            record_ids.add(identifier)

            if expected_source == "automatic_brep_boundary_pair":
                identifier_match = re.fullmatch(
                    r"brep-boundary-(\d{4})-(\d{4})-"
                    r"(?:plane|cylinder|solution)-(\d{3})",
                    identifier,
                )
                if identifier_match is None or status != "measured":
                    return (
                        "prismatic reference wall evidence has invalid BREP "
                        "provenance"
                    )
                left_face = int(identifier_match.group(1))
                right_face = int(identifier_match.group(2))
                face_pair = frozenset({left_face, right_face})
                existing_pairs = prismatic_face_pairs_by_solid.setdefault(
                    expected_solid_id, set()
                )
                if left_face >= right_face or face_pair in existing_pairs:
                    return (
                        "prismatic reference wall evidence repeats or reverses "
                        "one boundary pair"
                    )
                existing_pairs.add(face_pair)
            elif re.fullmatch(r"face-normal-\d{4}", identifier) is None:
                return "automatic reference wall evidence has invalid face provenance"

            if status == "measured":
                point = _reference_measurement_vector(record.get("point_mm"))
                normal = _reference_measurement_vector(
                    record.get("normal"), unit=True
                )
                end = _reference_measurement_vector(record.get("end_mm"))
                thickness = record.get("thickness_mm")
                if (
                    point is None
                    or normal is None
                    or end is None
                    or not _bounded_geometry_number(thickness, minimum=0.0)
                    or thickness <= 0.0
                    or any(
                        not math.isclose(
                            actual,
                            start + axis * float(thickness),
                            rel_tol=1e-9,
                            abs_tol=1e-7,
                        )
                        for actual, start, axis in zip(
                            end, point, normal, strict=True
                        )
                    )
                ):
                    return (
                        f"reference measured_geometry wall summary {summary_index} "
                        f"record {record_index} is inconsistent"
                    )
                measured_summary_records.append(
                    (float(thickness), point, expected_solid_id)
                )
            else:
                point = record.get("point_mm")
                normal = record.get("normal")
                has_null_geometry = point is None and normal is None
                has_valid_geometry = (
                    _reference_measurement_vector(point) is not None
                    and _reference_measurement_vector(normal, unit=True) is not None
                )
                if (
                    not isinstance(record.get("error"), str)
                    or not record["error"]
                    or not (has_null_geometry or has_valid_geometry)
                ):
                    return (
                        f"reference measured_geometry wall summary {summary_index} "
                        f"record {record_index} has invalid failure evidence"
                    )

            expected_flat_records.append(
                {**record, "solid_id": expected_solid_id}
            )

        if (
            summary_scope == "complete_axis_aligned_box_face_centers"
            and record_ids
            != {f"face-normal-{index:04d}" for index in range(6)}
        ):
            return (
                "complete box reference wall evidence must cover exactly six "
                "face centers"
            )

        measured_count = len(measured_summary_records)
        sample_count = coverage.get("sample_count")
        evaluated_count = detailed_coverage.get("evaluated_sample_count")
        requested_count = detailed_coverage.get("requested_sample_count")
        coverage_fraction = detailed_coverage.get("coverage_fraction")
        required_fraction = detailed_coverage.get("required_coverage_fraction")
        if (
            coverage.get("adequate") is not summary_complete
            or coverage.get("bounded") is not True
            or coverage.get("method") != summary_scope
            or isinstance(sample_count, bool)
            or not isinstance(sample_count, int)
            or sample_count != len(summary_records)
            or detailed_coverage.get("adequate") is not summary_complete
            or detailed_coverage.get("bounded") is not True
            or isinstance(evaluated_count, bool)
            or not isinstance(evaluated_count, int)
            or evaluated_count != measured_count
            or isinstance(requested_count, bool)
            or not isinstance(requested_count, int)
            or requested_count != len(summary_records)
            or detailed_coverage.get("critical_zone_ids") != []
            or not _bounded_geometry_number(coverage_fraction, minimum=0.0)
            or float(coverage_fraction) != 0.0
            or not _bounded_geometry_number(required_fraction, minimum=0.0)
            or float(required_fraction) != 1.0
            or detailed_coverage.get("maximum_sample_spacing_mm") is not None
            or detailed_coverage.get("scope") != summary_scope
        ):
            return (
                f"reference measured_geometry wall summary {summary_index} "
                "coverage is inconsistent"
            )

        summary_minimum = summary.get("minimum_wall_thickness_mm")
        summary_coordinate = summary.get(
            "minimum_wall_thickness_coordinate_mm"
        )
        if summary_complete:
            if (
                not measured_summary_records
                or measured_count != len(summary_records)
            ):
                return (
                    "complete reference wall summary requires only measured "
                    "records"
                )
            expected_minimum = min(
                measured_summary_records, key=lambda item: item[0]
            )
            coordinate = _reference_measurement_vector(summary_coordinate)
            if (
                not _bounded_geometry_number(summary_minimum, minimum=0.0)
                or summary_minimum <= 0.0
                or coordinate is None
                or not math.isclose(
                    float(summary_minimum),
                    expected_minimum[0],
                    rel_tol=1e-9,
                    abs_tol=1e-7,
                )
                or any(
                    not math.isclose(
                        actual, expected, rel_tol=1e-9, abs_tol=1e-7
                    )
                    for actual, expected in zip(
                        coordinate, expected_minimum[1], strict=True
                    )
                )
            ):
                return (
                    f"reference measured_geometry wall summary {summary_index} "
                    "minimum is inconsistent"
                )
            summary_minima.append(
                (float(summary_minimum), coordinate, expected_solid_id)
            )
        elif summary_minimum is not None or summary_coordinate is not None:
            return "incomplete reference wall summary cannot claim a minimum"
        summary_completeness.append(summary_complete)

    if wall_records != expected_flat_records:
        return (
            "reference measured_geometry flat wall evidence does not match "
            "the per-solid summaries"
        )
    expected_wall_scope = (
        wall_summaries[0]["wall_thickness_scope"]
        if solid_count == 1
        else "all_solid_set_members"
    )
    if wall_scope != expected_wall_scope or wall_complete is not all(
        summary_completeness
    ):
        return "reference measured_geometry aggregate wall scope is inconsistent"

    for actual in matched_actuals:
        actual_solid_id = actual["solid_id"]
        summary = wall_summaries[expected_solid_ids.index(actual_solid_id)]
        if (
            summary["wall_thickness_scope"]
            == "complete_axis_aligned_z_prismatic_boundary_pairs"
            and not any(
                set(actual["face_indices"]) & pair
                for pair in prismatic_face_pairs_by_solid.get(
                    actual_solid_id, []
                )
            )
        ):
            return (
                "prismatic reference wall evidence is not linked to every "
                "matched hole"
            )

    minimum_wall = facts.get("minimum_wall_thickness_mm")
    minimum_coordinate = facts.get("minimum_wall_thickness_coordinate_mm")
    minimum_solid_id = facts.get("minimum_wall_solid_id")
    if wall_complete:
        if len(summary_minima) != solid_count:
            return "complete reference wall evidence requires every solid minimum"
        expected_minimum = min(summary_minima, key=lambda item: item[0])
        coordinate = _reference_measurement_vector(minimum_coordinate)
        if (
            not _bounded_geometry_number(minimum_wall, minimum=0.0)
            or minimum_wall <= 0.0
            or coordinate is None
            or minimum_solid_id != expected_minimum[2]
            or not math.isclose(
                float(minimum_wall),
                expected_minimum[0],
                rel_tol=1e-9,
                abs_tol=1e-7,
            )
            or any(
                not math.isclose(
                    actual, expected, rel_tol=1e-9, abs_tol=1e-7
                )
                for actual, expected in zip(
                    coordinate, expected_minimum[1], strict=True
                )
            )
        ):
            return "reference measured_geometry wall minimum is inconsistent"
    elif (
        minimum_wall is not None
        or minimum_coordinate is not None
        or minimum_solid_id is not None
    ):
        return "incomplete reference wall evidence cannot claim a minimum"
    return None


def _verify_reference_facts(
    result: CadResult,
    expected: dict[str, Any],
    posed_output_path: Path | None,
    expected_hole_probes: list[dict[str, Any]],
) -> CadResult:
    if not result.ok:
        return result
    facts = result.facts
    expected_fact_keys = _REFERENCE_FACT_KEYS | (
        {"measured_geometry"} if expected_hole_probes else set()
    )
    if set(facts) != expected_fact_keys:
        return CadResult(
            status="protocol_error",
            error_type="InvalidReferenceFacts",
            error="reference facts have missing or unexpected fields",
            containment_backend=result.containment_backend,
        )
    exact_fields = (
        "artifact_id",
        "body_id",
        "source_sha256",
        "source_size_bytes",
        "source_datum_id",
        "target_frame_id",
        "transform_id",
        "pose",
        "length_unit",
        "coordinate_convention",
    )
    if any(facts.get(field) != expected[field] for field in exact_fields):
        return CadResult(
            status="protocol_error",
            error_type="ReferenceOwnershipMismatch",
            error="reference facts do not match the exact staged request",
            containment_backend=result.containment_backend,
        )
    posed_export = facts.get("posed_export")
    if posed_output_path is None:
        if posed_export is not None:
            return CadResult(
                status="protocol_error",
                error_type="UnexpectedReferenceExport",
                error="reference facts claim an export that the caller did not request",
                containment_backend=result.containment_backend,
            )
    elif not isinstance(posed_export, dict) or set(posed_export) != _POSED_EXPORT_FACT_KEYS:
        return CadResult(
            status="protocol_error",
            error_type="InvalidReferenceExport",
            error="posed reference export provenance is missing or malformed",
            containment_backend=result.containment_backend,
        )
    if (
        facts.get("kind") != "reference_step_geometry"
        or isinstance(facts.get("solid_count"), bool)
        or not isinstance(facts.get("solid_count"), int)
        or facts["solid_count"] < 1
        or facts.get("solid_policy") != "all_relevant_solids"
        or facts.get("is_valid") is not True
        or not _bounded_geometry_number(facts.get("volume_mm3"), minimum=0.0)
        or facts["volume_mm3"] <= 0.0
    ):
        return CadResult(
            status="protocol_error",
            error_type="InvalidReferenceFacts",
            error="reference facts require a valid positive-volume all-solid set",
            containment_backend=result.containment_backend,
        )
    bbox = facts.get("bbox_mm")
    center = facts.get("center_of_mass_mm")
    if (
        not _valid_reference_bounds(bbox)
        or not _valid_reference_obb(facts.get("obb_mm"))
        or not _valid_reference_solids(
            facts.get("solids"),
            count=facts["solid_count"],
            requested_body_id=expected["body_id"],
        )
        or not isinstance(center, list)
        or len(center) != 3
    ):
        return CadResult(
            status="protocol_error",
            error_type="InvalidReferenceFacts",
            error="reference facts require exact bbox and center-of-mass vectors",
            containment_backend=result.containment_backend,
        )
    vectors = [bbox.get("min"), bbox.get("max"), center]
    if any(
        not isinstance(vector, list)
        or len(vector) != 3
        or any(
            not _bounded_geometry_number(value, minimum=-1_000_000.0)
            or value > 1_000_000.0
            for value in vector
        )
        for vector in vectors
    ):
        return CadResult(
            status="protocol_error",
            error_type="InvalidReferenceFacts",
            error="reference bbox or center-of-mass values are invalid",
            containment_backend=result.containment_backend,
        )
    if posed_output_path is not None:
        assert isinstance(posed_export, dict)
        try:
            if posed_output_path.is_symlink():
                raise OSError("posed reference export must not be a symlink")
            output_resolved = posed_output_path.resolve(strict=True)
            if output_resolved != posed_output_path:
                raise OSError("posed reference export path changed identity")
            actual_sha256, actual_size = _hash_regular_file_no_follow(
                posed_output_path
            )
        except OSError:
            return CadResult(
                status="protocol_error",
                error_type="InvalidReferenceExport",
                error="posed reference export is missing or unreadable",
                containment_backend=result.containment_backend,
            )
        exact_export_fields = {
            "path": str(posed_output_path),
            "sha256": actual_sha256,
            "size_bytes": actual_size,
            "source_sha256": expected["source_sha256"],
            "source_size_bytes": expected["source_size_bytes"],
            "target_frame_id": expected["target_frame_id"],
            "pose": expected["pose"],
            "length_unit": "mm",
            "coordinate_convention": "right-handed-z-up",
            "solid_count": facts["solid_count"],
            "solid_policy": facts["solid_policy"],
            "solids": facts["solids"],
            "is_valid": True,
            "reimport_verified": True,
            "volume_mm3": facts["volume_mm3"],
            "bbox_mm": facts["bbox_mm"],
            "obb_mm": facts["obb_mm"],
            "center_of_mass_mm": facts["center_of_mass_mm"],
        }
        if (
            not output_resolved.is_file()
            or actual_size <= 0
            or posed_export != exact_export_fields
        ):
            return CadResult(
                status="protocol_error",
                error_type="InvalidReferenceExport",
                error=(
                    "posed reference export bytes or provenance do not match "
                    "the exact re-imported geometry"
                ),
                containment_backend=result.containment_backend,
            )
        if expected_hole_probes:
            measurement_error = _reference_measurement_error(
                facts.get("measured_geometry"),
                expected_hole_probes=expected_hole_probes,
                reference_facts=facts,
                posed_export=posed_export,
            )
            if measurement_error is not None:
                return CadResult(
                    status="protocol_error",
                    error_type="InvalidReferenceMeasurement",
                    error=measurement_error,
                    containment_backend=result.containment_backend,
                )
    return result


def run_reference_step_facts(
    step_path: str | Path,
    *,
    artifact_id: str,
    expected_sha256: str,
    expected_size_bytes: int,
    source_datum_id: str,
    target_frame_id: str,
    transform_id: str,
    translation_mm: tuple[float, float, float] | list[float],
    rotation_quat_wxyz: tuple[float, float, float, float] | list[float],
    body_id: str | None = None,
    posed_output_path: str | Path | None = None,
    hole_probes: list[dict[str, Any]] | None = None,
    timeout_s: int = 60,
) -> CadResult:
    """Measure an explicitly approved, hash-bound STEP body under containment."""

    output_target: Path | None = None
    try:
        if not isinstance(expected_sha256, str) or not _SHA256.fullmatch(
            expected_sha256
        ):
            raise _RunnerInputError(
                "InvalidReferenceBinding",
                "expected_sha256 must be 64 lowercase hexadecimal characters",
            )
        if (
            isinstance(expected_size_bytes, bool)
            or not isinstance(expected_size_bytes, int)
            or expected_size_bytes <= 0
            or expected_size_bytes > MAX_REFERENCE_STEP_BYTES
        ):
            raise _RunnerInputError(
                "InvalidReferenceBinding",
                f"expected_size_bytes must be 1..{MAX_REFERENCE_STEP_BYTES}",
            )
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s <= 0:
            raise _RunnerInputError(
                "InvalidConfig", "timeout_s must be a positive integer"
            )
        canonical_artifact_id = _validated_id(
            artifact_id, field="artifact_id", prefix="inp-"
        )
        binding = {
            "artifact_id": canonical_artifact_id,
            "body_id": _validated_id(
                body_id or f"body:{canonical_artifact_id}:solid:0",
                field="body_id",
                prefix="body:",
            ),
            "source_sha256": expected_sha256,
            "source_size_bytes": expected_size_bytes,
            "source_datum_id": _validated_id(
                source_datum_id, field="source_datum_id"
            ),
            "target_frame_id": _validated_id(
                target_frame_id, field="target_frame_id", prefix="frm-"
            ),
            "transform_id": _validated_id(
                transform_id, field="transform_id", prefix="xf-"
            ),
            "pose": _validated_pose(translation_mm, rotation_quat_wxyz),
            "length_unit": "mm",
            "coordinate_convention": "right-handed-z-up",
        }
        measured_hole_probes = _validated_reference_hole_probes(hole_probes)
        output_target = _prepare_reference_export_path(posed_output_path)
        if measured_hole_probes and output_target is None:
            raise _RunnerInputError(
                "InvalidOutputPath",
                "reference hole probes require a posed_output_path",
            )
        with tempfile.TemporaryDirectory(prefix="lattice-reference-config-") as temporary:
            config_root = Path(temporary).resolve()
            staged_step = config_root / "reference.step"
            _stage_reference_step(
                step_path,
                staged_step,
                expected_sha256=expected_sha256,
                expected_size_bytes=expected_size_bytes,
            )
            config_path = _write_config(
                config_root,
                {
                    **binding,
                    "source_path": str(staged_step),
                    "posed_export_path": (
                        str(output_target) if output_target is not None else None
                    ),
                    "hole_probes": measured_hole_probes,
                },
            )
            writable_paths = [config_root]
            if output_target is not None:
                writable_paths.append(output_target.parent)
            process = _run_contained(
                [sys.executable, "-m", "cad_runner.reference_geometry", str(config_path)],
                timeout_s=timeout_s,
                writable_paths=writable_paths,
                trust_mode="trusted_codegen",
            )
            staged_sha256 = hashlib.sha256(staged_step.read_bytes()).hexdigest()
            staged_size = staged_step.stat().st_size
            if staged_sha256 != expected_sha256 or staged_size != expected_size_bytes:
                raise _RunnerInputError(
                    "ReferenceInputChanged",
                    "staged reference STEP changed during contained execution",
                )
            verified = _verify_reference_facts(
                _decode_protocol(process),
                binding,
                output_target,
                measured_hole_probes,
            )
            if not verified.ok:
                _discard_failed_reference_export(output_target)
            return verified
    except ContainmentUnavailable as exc:
        _discard_failed_reference_export(output_target)
        return CadResult(
            status="containment_error",
            error_type=type(exc).__name__,
            error=_bounded_text(exc),
        )
    except (OSError, ValueError) as exc:
        _discard_failed_reference_export(output_target)
        return _policy_failure(exc)


def run_part_script(
    script: str | Path,
    params: dict[str, Any],
    out_dir: str | Path,
    name: str = "part",
    hole_probes: list[dict[str, Any]] | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    *,
    wall_probes: list[dict[str, Any]] | None = None,
    trust_mode: TrustMode = "trusted_codegen",
    cancel_probe: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> CadResult:
    """Run deterministic codegen under source policy and host containment."""

    try:
        if trust_mode not in {
            "trusted_codegen",
            "untrusted_recipe",
            "generated_cad",
        }:
            raise ValueError(f"unknown trust mode {trust_mode!r}")
        if not isinstance(params, dict):
            raise _RunnerInputError("InvalidConfig", "params must be an object")
        if hole_probes is None:
            probes = []
        elif not isinstance(hole_probes, list) or not all(
            isinstance(probe, dict) for probe in hole_probes
        ):
            raise _RunnerInputError(
                "InvalidConfig", "hole_probes must be a list of objects"
            )
        else:
            probes = hole_probes
        if wall_probes is None:
            measured_wall_probes = []
        elif not isinstance(wall_probes, list) or not all(
            isinstance(probe, dict) for probe in wall_probes
        ):
            raise _RunnerInputError(
                "InvalidConfig", "wall_probes must be a list of objects"
            )
        else:
            measured_wall_probes = wall_probes
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s <= 0:
            raise _RunnerInputError("InvalidConfig", "timeout_s must be a positive integer")
        if cancel_probe is not None and not callable(cancel_probe):
            raise _RunnerInputError("InvalidConfig", "cancel_probe must be callable")
        if deadline is not None and (
            isinstance(deadline, bool)
            or not isinstance(deadline, (int, float))
            or not math.isfinite(deadline)
        ):
            raise _RunnerInputError(
                "InvalidConfig", "deadline must be a finite monotonic timestamp"
            )
        source_path = _regular_file(
            script, suffixes={".py"}, error_type="InvalidScriptPath"
        )
        if source_path.stat().st_size > MAX_SOURCE_BYTES:
            raise SourcePolicyError(
                "source_too_large",
                f"source exceeds the {MAX_SOURCE_BYTES}-byte admission limit",
            )
        source = source_path.read_text(encoding="utf-8")
        source_policy = (
            "untrusted_recipe" if trust_mode == "generated_cad" else trust_mode
        )
        validate_source(source, policy=source_policy)
        safe_name = _validated_name(name)
        _validate_json_value(params, path="params")
        _validate_json_value(probes, path="hole_probes")
        _validate_json_value(measured_wall_probes, path="wall_probes")
        output_root = _prepare_out_dir(out_dir)
        for suffix in (".step", ".stl", ".glb"):
            expected_output = output_root / f"{safe_name}{suffix}"
            if expected_output.exists() or expected_output.is_symlink():
                raise _RunnerInputError(
                    "InvalidOutputPath",
                    f"expected output {expected_output.name!r} must not pre-exist",
                )
        with tempfile.TemporaryDirectory(prefix="lattice-cad-source-") as source_temp:
            source_root = Path(source_temp).resolve()
            staged_source = source_root / "script.py"
            with staged_source.open("wb") as file:
                file.write(source.encode("utf-8"))
                file.flush()
                os.fsync(file.fileno())
            staged_source.chmod(stat.S_IRUSR)
            with tempfile.TemporaryDirectory(prefix="lattice-cad-config-") as temporary:
                config_root = Path(temporary).resolve()
                with tempfile.TemporaryDirectory(
                    prefix="lattice-cad-exports-"
                ) as export_temp:
                    export_root = Path(export_temp).resolve()
                    config_path = _write_config(
                        config_root,
                        {
                            "script": str(staged_source),
                            "params": params,
                            "out_dir": str(export_root),
                            "name": safe_name,
                            "hole_probes": probes,
                            "wall_probes": measured_wall_probes,
                        },
                    )
                    execution_controls: dict[str, Any] = {}
                    if cancel_probe is not None:
                        execution_controls["cancel_probe"] = cancel_probe
                    if deadline is not None:
                        execution_controls["deadline"] = float(deadline)
                    process = _run_contained(
                        [
                            sys.executable,
                            "-I",
                            "-m",
                            "cad_runner.driver",
                            str(config_path),
                        ],
                        timeout_s=timeout_s,
                        writable_paths=[export_root],
                        readable_paths=[source_root, config_root, export_root],
                        trust_mode=trust_mode,
                        **execution_controls,
                    )
                    staged_result = _verify_part_exports(
                        _decode_protocol(process), export_root, safe_name
                    )
                    return _retain_part_exports(
                        staged_result,
                        export_root,
                        output_root,
                        safe_name,
                    )
    except ContainmentUnavailable as exc:
        return CadResult(
            status="containment_error",
            error_type=type(exc).__name__,
            error=_bounded_text(exc),
        )
    except (OSError, UnicodeError, ValueError, SourcePolicyError) as exc:
        return _policy_failure(exc)


def run_generated_part_source(
    source: str,
    params: dict[str, Any],
    out_dir: str | Path,
    *,
    name: str = "part",
    hole_probes: list[dict[str, Any]] | None = None,
    wall_probes: list[dict[str, Any]] | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    cancel_probe: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> CadResult:
    """Run model-authored CadQuery source under the generated-CAD trust boundary.

    This intentionally accepts source text instead of a caller-controlled script
    path and exposes no process, environment, runtime, readable-root, or trust-mode
    controls.  The source is frozen in a runner-owned temporary directory before
    the existing parent-verifying part runner admits and executes it.
    """

    try:
        if not isinstance(source, str):
            raise _RunnerInputError(
                "InvalidGeneratedSource", "generated CAD source must be text"
            )
        encoded = source.encode("utf-8")
        if len(encoded) > MAX_SOURCE_BYTES:
            raise SourcePolicyError(
                "source_too_large",
                f"source exceeds the {MAX_SOURCE_BYTES}-byte admission limit",
            )
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, int)
            or not 1 <= timeout_s <= MAX_GENERATED_TIMEOUT_S
        ):
            raise _RunnerInputError(
                "InvalidConfig",
                f"timeout_s must be an integer from 1 to {MAX_GENERATED_TIMEOUT_S}",
            )
        for probe_name, probes in (
            ("hole_probes", hole_probes),
            ("wall_probes", wall_probes),
        ):
            if probes is not None and (
                not isinstance(probes, list)
                or len(probes) > MAX_GENERATED_PROBES
                or not all(isinstance(probe, dict) for probe in probes)
            ):
                raise _RunnerInputError(
                    "InvalidConfig",
                    f"{probe_name} must contain at most "
                    f"{MAX_GENERATED_PROBES} objects",
                )
        with tempfile.TemporaryDirectory(
            prefix="lattice-generated-cad-source-"
        ) as temporary:
            source_root = Path(temporary).resolve()
            source_path = source_root / "generated.py"
            with source_path.open("xb") as file:
                file.write(encoded)
                file.flush()
                os.fsync(file.fileno())
            source_path.chmod(stat.S_IRUSR)
            return run_part_script(
                source_path,
                params,
                out_dir,
                name=name,
                hole_probes=hole_probes,
                timeout_s=timeout_s,
                wall_probes=wall_probes,
                trust_mode="generated_cad",
                cancel_probe=cancel_probe,
                deadline=deadline,
            )
    except (OSError, UnicodeError, ValueError, SourcePolicyError) as exc:
        return _policy_failure(exc)


def _prepare_generated_stl_path(path: str | Path) -> Path:
    try:
        candidate = Path(path)
    except TypeError as exc:
        raise _RunnerInputError(
            "InvalidOutputPath", "canonical STL output must be a filesystem path"
        ) from exc
    if candidate.name in {"", ".", ".."} or candidate.suffix.lower() != ".stl":
        raise _RunnerInputError(
            "InvalidOutputPath", "canonical STL output must use the .stl suffix"
        )
    if candidate.exists() or candidate.is_symlink() or candidate.parent.is_symlink():
        raise _RunnerInputError(
            "InvalidOutputPath", "canonical STL output path must not pre-exist"
        )
    try:
        parent = candidate.parent.resolve(strict=True)
    except OSError as exc:
        raise _RunnerInputError(
            "InvalidOutputPath", "canonical STL output parent is missing"
        ) from exc
    if not parent.is_dir() or Path(os.path.abspath(candidate.parent)) != parent:
        raise _RunnerInputError(
            "InvalidOutputPath",
            "canonical STL output must not traverse or alias symlinked directories",
        )
    return parent / candidate.name


def _discard_generated_stl(path: Path | None) -> None:
    if path is None:
        return
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
    except OSError:
        pass


def _retain_verified_generated_stl(
    result: CadResult,
    *,
    staged_path: Path,
    output_path: Path,
) -> CadResult:
    """Atomically retain a verified private STL in the caller output directory."""

    if not result.ok:
        return result
    temporary_path: Path | None = None
    retained = False
    try:
        with staged_path.open("rb") as source, tempfile.NamedTemporaryFile(
            mode="wb",
            dir=output_path.parent,
            prefix=f".{output_path.name}.retain-",
            suffix=".tmp",
            delete=False,
        ) as destination:
            temporary_path = Path(destination.name)
            shutil.copyfileobj(source, destination)
            destination.flush()
            os.fsync(destination.fileno())
        if output_path.exists() or output_path.is_symlink():
            raise FileExistsError("canonical STL output path appeared during retention")
        os.replace(temporary_path, output_path)
        temporary_path = None
        retained = True
        retained_sha256, retained_size = _hash_regular_file_no_follow(output_path)
        if (
            retained_sha256 != result.facts.get("canonical_stl_sha256")
            or retained_size != result.facts.get("canonical_stl_size_bytes")
        ):
            raise OSError("retained canonical STL differs from verified private output")
    except (OSError, TypeError) as exc:
        if temporary_path is not None:
            _discard_generated_stl(temporary_path)
        if retained:
            _discard_generated_stl(output_path)
        return CadResult(
            status="protocol_error",
            error_type="ArtifactRetentionError",
            error=_bounded_text(f"could not retain verified generated STL: {exc}"),
            containment_backend=result.containment_backend,
        )

    return CadResult(
        status="ok",
        facts={**result.facts, "exports": {"stl": str(output_path)}},
        containment_backend=result.containment_backend,
    )


def _verified_generated_artifact_result(
    result: CadResult,
    *,
    output_path: Path,
    expected_step_sha256: str,
    expected_step_size: int,
    expected_stl_sha256: str | None,
    expected_stl_size: int | None,
) -> CadResult:
    if not result.ok:
        _discard_generated_stl(output_path)
        return result
    facts = result.facts
    required = {
        "bounding_box_mm",
        "canonical_stl_sha256",
        "canonical_stl_size_bytes",
        "center_of_mass_mm",
        # Exact-match contract, same as the reference path: a new measurement is
        # declared here or it does not cross the containment boundary.
        "cylindrical_surface_count",
        "hole_count",
        "is_valid",
        "kind",
        "scalar_measurements",
        "solid_count",
        "solids",
        "source_sha256",
        "source_size_bytes",
        "stl_mesh",
        "tessellation",
        "volume_mm3",
    }
    solid_count = facts.get("solid_count")
    if (
        set(facts) != required
        or facts.get("kind") != "verified_generated_step_artifact"
        or facts.get("source_sha256") != expected_step_sha256
        or facts.get("source_size_bytes") != expected_step_size
        or isinstance(solid_count, bool)
        or not isinstance(solid_count, int)
        or not 1 <= solid_count <= MAX_GENERATED_ARTIFACT_BODIES
        or facts.get("is_valid") is not True
    ):
        _discard_generated_stl(output_path)
        return CadResult(
            status="protocol_error",
            error_type="InvalidGeneratedArtifactFacts",
            error="contained generated-artifact evidence is invalid",
            containment_backend=result.containment_backend,
        )
    try:
        stl_sha256, stl_size = _hash_regular_file_no_follow(output_path)
    except OSError as exc:
        _discard_generated_stl(output_path)
        return CadResult(
            status="protocol_error",
            error_type="InvalidGeneratedArtifactExport",
            error=_bounded_text(exc),
            containment_backend=result.containment_backend,
        )
    if (
        not 0 < stl_size <= MAX_GENERATED_ARTIFACT_BYTES
        or facts.get("canonical_stl_sha256") != stl_sha256
        or facts.get("canonical_stl_size_bytes") != stl_size
        or (expected_stl_sha256 is not None and stl_sha256 != expected_stl_sha256)
        or (expected_stl_size is not None and stl_size != expected_stl_size)
    ):
        _discard_generated_stl(output_path)
        return CadResult(
            status="protocol_error",
            error_type="GeneratedArtifactBindingMismatch",
            error="canonical STL does not match its contained STEP derivation",
            containment_backend=result.containment_backend,
        )
    return CadResult(
        status="ok",
        facts={**facts, "exports": {"stl": str(output_path)}},
        containment_backend=result.containment_backend,
    )


def _verify_generated_step_artifact(
    step_path: str | Path,
    *,
    expected_sha256: str,
    expected_size_bytes: int,
    expected_solid_count: int,
    canonical_stl_path: str | Path,
    expected_stl_sha256: str | None = None,
    expected_stl_size_bytes: int | None = None,
    timeout_s: int = 60,
    cancel_probe: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> CadResult:
    """Reimport one hash-bound STEP under an explicit solid-count contract.

    Native parsing and tessellation run in a killable child under the strong
    generated-CAD profile.  The caller cannot choose a weaker trust mode or
    add readable/process/environment capabilities.
    """

    output_path: Path | None = None
    try:
        if not isinstance(expected_sha256, str) or not _SHA256.fullmatch(
            expected_sha256
        ):
            raise _RunnerInputError(
                "InvalidGeneratedArtifactBinding",
                "expected_sha256 must be lowercase hexadecimal",
            )
        if (
            isinstance(expected_size_bytes, bool)
            or not isinstance(expected_size_bytes, int)
            or not 0 < expected_size_bytes <= MAX_GENERATED_ARTIFACT_BYTES
        ):
            raise _RunnerInputError(
                "InvalidGeneratedArtifactBinding",
                "expected_size_bytes is outside the generated artifact bound",
            )
        if (
            isinstance(expected_solid_count, bool)
            or not isinstance(expected_solid_count, int)
            or not 1 <= expected_solid_count <= MAX_GENERATED_ARTIFACT_BODIES
        ):
            raise _RunnerInputError(
                "InvalidGeneratedArtifactBinding",
                "expected_solid_count is outside the generated artifact bound",
            )
        if (expected_stl_sha256 is None) != (expected_stl_size_bytes is None):
            raise _RunnerInputError(
                "InvalidGeneratedArtifactBinding",
                "expected STL hash and size must be supplied together",
            )
        if expected_stl_sha256 is not None and (
            not isinstance(expected_stl_sha256, str)
            or not _SHA256.fullmatch(expected_stl_sha256)
            or isinstance(expected_stl_size_bytes, bool)
            or not isinstance(expected_stl_size_bytes, int)
            or not 0 < expected_stl_size_bytes <= MAX_GENERATED_ARTIFACT_BYTES
        ):
            raise _RunnerInputError(
                "InvalidGeneratedArtifactBinding", "expected STL binding is invalid"
            )
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, int)
            or not 1 <= timeout_s <= MAX_GENERATED_TIMEOUT_S
        ):
            raise _RunnerInputError(
                "InvalidConfig",
                f"timeout_s must be an integer from 1 to {MAX_GENERATED_TIMEOUT_S}",
            )
        if cancel_probe is not None and not callable(cancel_probe):
            raise _RunnerInputError("InvalidConfig", "cancel_probe must be callable")
        if deadline is not None and (
            isinstance(deadline, bool)
            or not isinstance(deadline, (int, float))
            or not math.isfinite(float(deadline))
        ):
            raise _RunnerInputError(
                "InvalidConfig", "deadline must be a finite monotonic timestamp"
            )
        output_path = _prepare_generated_stl_path(canonical_stl_path)
        with tempfile.TemporaryDirectory(
            prefix="lattice-generated-artifact-config-"
        ) as temporary:
            config_root = Path(temporary).resolve()
            staged_step = config_root / "artifact.step"
            staged_output_path = config_root / "canonical.stl"
            _stage_reference_step(
                step_path,
                staged_step,
                expected_sha256=expected_sha256,
                expected_size_bytes=expected_size_bytes,
            )
            config_path = _write_config(
                config_root,
                {
                    "canonical_stl_path": str(staged_output_path),
                    "expected_solid_count": expected_solid_count,
                    "source_path": str(staged_step),
                    "source_sha256": expected_sha256,
                    "source_size_bytes": expected_size_bytes,
                },
            )
            controls: dict[str, Any] = {}
            if cancel_probe is not None:
                controls["cancel_probe"] = cancel_probe
            if deadline is not None:
                controls["deadline"] = float(deadline)
            process = _run_contained(
                [
                    sys.executable,
                    "-I",
                    "-m",
                    "cad_runner.generated_artifact",
                    str(config_path),
                ],
                timeout_s=timeout_s,
                writable_paths=[config_root],
                readable_paths=[config_root],
                trust_mode="generated_cad",
                **controls,
            )
            staged_sha256, staged_size = _hash_regular_file_no_follow(staged_step)
            if (staged_sha256, staged_size) != (
                expected_sha256,
                expected_size_bytes,
            ):
                raise _RunnerInputError(
                    "GeneratedArtifactInputChanged",
                    "staged generated STEP changed during contained verification",
                )
            verified = _verified_generated_artifact_result(
                _decode_protocol(process),
                output_path=staged_output_path,
                expected_step_sha256=expected_sha256,
                expected_step_size=expected_size_bytes,
                expected_stl_sha256=expected_stl_sha256,
                expected_stl_size=expected_stl_size_bytes,
            )
            return _retain_verified_generated_stl(
                verified,
                staged_path=staged_output_path,
                output_path=output_path,
            )
    except ContainmentUnavailable as exc:
        _discard_generated_stl(output_path)
        return CadResult(
            status="containment_error",
            error_type=type(exc).__name__,
            error=_bounded_text(exc),
        )
    except (OSError, ValueError) as exc:
        _discard_generated_stl(output_path)
        return _policy_failure(exc)


def verify_generated_step_artifact(
    step_path: str | Path,
    *,
    expected_sha256: str,
    expected_size_bytes: int,
    canonical_stl_path: str | Path,
    expected_stl_sha256: str | None = None,
    expected_stl_size_bytes: int | None = None,
    timeout_s: int = 60,
    cancel_probe: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> CadResult:
    """Verify an undeclared artifact under the strict single-solid contract."""

    return _verify_generated_step_artifact(
        step_path,
        expected_sha256=expected_sha256,
        expected_size_bytes=expected_size_bytes,
        expected_solid_count=1,
        canonical_stl_path=canonical_stl_path,
        expected_stl_sha256=expected_stl_sha256,
        expected_stl_size_bytes=expected_stl_size_bytes,
        timeout_s=timeout_s,
        cancel_probe=cancel_probe,
        deadline=deadline,
    )


def verify_generated_step_artifact_with_declared_structure(
    step_path: str | Path,
    *,
    expected_sha256: str,
    expected_size_bytes: int,
    expected_solid_count: int,
    canonical_stl_path: str | Path,
    expected_stl_sha256: str | None = None,
    expected_stl_size_bytes: int | None = None,
    timeout_s: int = 60,
    cancel_probe: Callable[[], bool] | None = None,
    deadline: float | None = None,
) -> CadResult:
    """Verify an artifact against its required, independently declared body count."""

    return _verify_generated_step_artifact(
        step_path,
        expected_sha256=expected_sha256,
        expected_size_bytes=expected_size_bytes,
        expected_solid_count=expected_solid_count,
        canonical_stl_path=canonical_stl_path,
        expected_stl_sha256=expected_stl_sha256,
        expected_stl_size_bytes=expected_stl_size_bytes,
        timeout_s=timeout_s,
        cancel_probe=cancel_probe,
        deadline=deadline,
    )


def _valid_transform_matrix(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 3
        and all(
            isinstance(row, list)
            and len(row) == 4
            and all(
                _bounded_geometry_number(component, minimum=-1_000_000.0)
                and component <= 1_000_000.0
                for component in row
            )
            for row in value
        )
    )


def _verify_interference_body_facts(
    value: object, expected_bodies: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]] | None:
    if not isinstance(value, list) or len(value) != len(expected_bodies):
        return None
    verified: dict[str, dict[str, Any]] = {}
    for body in value:
        if not isinstance(body, dict) or set(body) != _INTERFERENCE_BODY_FACT_KEYS:
            return None
        body_id = body.get("body_id")
        expected = expected_bodies.get(body_id) if isinstance(body_id, str) else None
        if expected is None or body_id in verified:
            return None
        if any(
            body.get(field) != expected[field]
            for field in (
                "body_id",
                "component_id",
                "pose",
                "source_frame_id",
                "source_sha256",
                "source_size_bytes",
                "target_frame_id",
            )
        ):
            return None
        solid_count = body.get("solid_count")
        solids = body.get("solids")
        if (
            isinstance(solid_count, bool)
            or not isinstance(solid_count, int)
            or solid_count < 1
            or body.get("solid_policy") != "all_relevant_solids"
            or not isinstance(solids, list)
            or len(solids) != solid_count
        ):
            return None
        solid_ids: set[str] = set()
        fingerprints: set[str] = set()
        for ordinal, solid in enumerate(solids):
            if not isinstance(solid, dict) or set(solid) != _INTERFERENCE_SOLID_FACT_KEYS:
                return None
            topology_path = solid.get("topology_path")
            if not isinstance(topology_path, str) or not topology_path.startswith("root/"):
                return None
            identity_seed = (
                f"{expected['source_sha256']}:{body_id}:"
                f"{topology_path.removeprefix('root/')}:{ordinal}"
            )
            expected_solid_id = (
                f"solid-{hashlib.sha256(identity_seed.encode()).hexdigest()[:20]}"
            )
            solid_id = solid.get("solid_id")
            fingerprint = solid.get("geometry_fingerprint")
            duplicate_of = solid.get("duplicate_geometry_of")
            if (
                solid.get("topology_ordinal") != ordinal
                or solid_id != expected_solid_id
                or solid_id in solid_ids
                or not isinstance(fingerprint, str)
                or not _SHA256.fullmatch(fingerprint)
                or solid.get("is_valid") is not True
                or not _bounded_geometry_number(solid.get("volume_mm3"), minimum=0.0)
                or solid["volume_mm3"] <= 0.0
                or not _valid_reference_bounds(solid.get("posed_bbox_mm"))
                or not _valid_transform_matrix(
                    solid.get("source_transform_matrix_3x4")
                )
                or not _valid_transform_matrix(
                    solid.get("posed_transform_matrix_3x4")
                )
                or not isinstance(solid.get("coincident_duplicate"), bool)
                or (
                    duplicate_of is not None
                    and (
                        not isinstance(duplicate_of, str)
                        or duplicate_of not in solid_ids
                        or fingerprint not in fingerprints
                    )
                )
                or (duplicate_of is None and solid["coincident_duplicate"])
            ):
                return None
            solid_ids.add(solid_id)
            fingerprints.add(fingerprint)
        verified[body_id] = body
    if set(verified) != set(expected_bodies):
        return None
    return verified


def _verify_interference_facts(
    result: CadResult,
    pairs: list[dict[str, Any]],
    expected_bodies: dict[str, dict[str, Any]],
) -> CadResult:
    if not result.ok:
        return result
    facts = result.facts
    if (
        set(facts) != _INTERFERENCE_FACT_KEYS
        or facts.get("kind") != "interference_geometry"
        or facts.get("length_unit") != "mm"
        or facts.get("coordinate_convention") != "right-handed-z-up"
        or facts.get("solid_policy") != "all_relevant_solids"
    ):
        return CadResult(
            status="protocol_error",
            error_type="InvalidInterferenceFacts",
            error="interference facts omit exact mm/right-handed-z-up semantics",
            containment_backend=result.containment_backend,
        )
    body_facts = _verify_interference_body_facts(
        facts.get("bodies"), expected_bodies
    )
    if body_facts is None:
        return CadResult(
            status="protocol_error",
            error_type="InvalidInterferenceFacts",
            error="interference body facts do not preserve the exact all-solid inputs",
            containment_backend=result.containment_backend,
        )
    records = facts.get("interference")
    if not isinstance(records, list) or len(records) != len(pairs):
        return CadResult(
            status="protocol_error",
            error_type="InvalidInterferenceFacts",
            error="interference facts do not match requested pair count",
            containment_backend=result.containment_backend,
        )
    for requested, record in zip(pairs, records, strict=True):
        expected_pair = [requested["id_a"], requested["id_b"]]
        expected_body_pair = [requested["body_id_a"], requested["body_id_b"]]
        expected_sha256_pair = [
            requested["source_sha256_a"],
            requested["source_sha256_b"],
        ]
        expected_body_a = body_facts[requested["body_id_a"]]
        expected_body_b = body_facts[requested["body_id_b"]]
        expected_solid_ids_pair = [
            [solid["solid_id"] for solid in expected_body_a["solids"]],
            [solid["solid_id"] for solid in expected_body_b["solids"]],
        ]
        expected_solid_count_pair = [
            expected_body_a["solid_count"],
            expected_body_b["solid_count"],
        ]
        if (
            not isinstance(record, dict)
            or set(record) != _INTERFERENCE_RECORD_KEYS
            or record.get("pair") != expected_pair
            or record.get("body_pair") != expected_body_pair
            or record.get("source_sha256_pair") != expected_sha256_pair
            or record.get("length_unit") != "mm"
            or record.get("coordinate_convention") != "right-handed-z-up"
            or record.get("solid_policy") != "all_relevant_solids"
            or record.get("solid_count_pair") != expected_solid_count_pair
            or record.get("solid_ids_pair") != expected_solid_ids_pair
            or not _bounded_geometry_number(
                record.get("common_volume_mm3"), minimum=0.0
            )
        ):
            return CadResult(
                status="protocol_error",
                error_type="InvalidInterferenceFacts",
                error="interference result body ownership, convention, or volume is invalid",
                containment_backend=result.containment_backend,
            )
    return result


def run_interference(
    pairs: list[dict[str, Any]],
    timeout_s: int = DEFAULT_TIMEOUT_S,
    *,
    length_unit: str = "mm",
    coordinate_convention: str = "right-handed-z-up",
) -> CadResult:
    """Measure hash-frozen, all-solid STEP pairs in one explicit target frame."""

    try:
        if not isinstance(pairs, list):
            raise _RunnerInputError("InvalidConfig", "interference pairs must be a list")
        if not pairs:
            raise _RunnerInputError("InvalidConfig", "interference pairs must not be empty")
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s <= 0:
            raise _RunnerInputError("InvalidConfig", "timeout_s must be a positive integer")
        if length_unit != "mm":
            raise _RunnerInputError(
                "InvalidInterferenceConvention",
                "interference length_unit must be 'mm'",
            )
        if coordinate_convention != "right-handed-z-up":
            raise _RunnerInputError(
                "InvalidInterferenceConvention",
                "interference coordinate_convention must be 'right-handed-z-up'",
            )
        _validate_json_value(pairs, path="pairs")
        canonical_pairs: list[dict[str, Any]] = []
        bodies: dict[str, dict[str, Any]] = {}
        requested_body_pairs: set[frozenset[str]] = set()
        for index, pair in enumerate(pairs):
            if not isinstance(pair, dict) or set(pair) != _INTERFERENCE_PAIR_KEYS:
                raise _RunnerInputError(
                    "InvalidConfig",
                    f"pairs[{index}] has an invalid exact protocol shape",
                )
            canonical: dict[str, Any] = {}
            for side in ("a", "b"):
                component_id = _validated_id(
                    pair[f"id_{side}"],
                    field=f"pairs[{index}].id_{side}",
                    prefix="cmp-",
                )
                body_id = _validated_id(
                    pair[f"body_id_{side}"],
                    field=f"pairs[{index}].body_id_{side}",
                    prefix="body:",
                )
                source_frame_id = _validated_id(
                    pair[f"source_frame_id_{side}"],
                    field=f"pairs[{index}].source_frame_id_{side}",
                )
                target_frame_id = _validated_id(
                    pair[f"target_frame_id_{side}"],
                    field=f"pairs[{index}].target_frame_id_{side}",
                    prefix="frm-",
                )
                source_path = str(
                    _regular_file(
                        pair[f"step_{side}"],
                        suffixes={".step", ".stp"},
                        error_type="InvalidStepInput",
                    )
                )
                pose = _validated_interference_pose(
                    pair[f"pose_{side}"], field=f"pairs[{index}].pose_{side}"
                )
                descriptor = {
                    "body_id": body_id,
                    "component_id": component_id,
                    "source_path": source_path,
                    "source_frame_id": source_frame_id,
                    "target_frame_id": target_frame_id,
                    "pose": pose,
                }
                previous = bodies.get(body_id)
                if previous is not None and previous != descriptor:
                    raise _RunnerInputError(
                        "AmbiguousInterferenceBody",
                        f"body {body_id!r} has conflicting geometry, frame, or pose",
                    )
                bodies[body_id] = descriptor
                canonical[f"id_{side}"] = component_id
                canonical[f"body_id_{side}"] = body_id
            if canonical["id_a"] == canonical["id_b"]:
                raise _RunnerInputError(
                    "InvalidInterferencePair",
                    f"pairs[{index}] cannot intersect one component with itself",
                )
            body_pair = frozenset((canonical["body_id_a"], canonical["body_id_b"]))
            if len(body_pair) != 2 or body_pair in requested_body_pairs:
                raise _RunnerInputError(
                    "InvalidInterferencePair",
                    f"pairs[{index}] repeats or self-pairs an exact body",
                )
            requested_body_pairs.add(body_pair)
            canonical_pairs.append(canonical)
        with tempfile.TemporaryDirectory(prefix="lattice-interference-config-") as temporary:
            config_root = Path(temporary).resolve()
            body_configs: list[dict[str, Any]] = []
            staged_by_body: dict[str, dict[str, Any]] = {}
            for body_index, body_id in enumerate(sorted(bodies)):
                descriptor = bodies[body_id]
                staged_path = config_root / f"body-{body_index:04d}.step"
                source_sha256, source_size = _stage_interference_step(
                    descriptor["source_path"], staged_path
                )
                staged = {
                    **descriptor,
                    "source_path": str(staged_path),
                    "source_sha256": source_sha256,
                    "source_size_bytes": source_size,
                }
                body_configs.append(staged)
                staged_by_body[body_id] = staged
            requested_pairs = []
            expected_pairs = []
            for pair in canonical_pairs:
                body_a = staged_by_body[pair["body_id_a"]]
                body_b = staged_by_body[pair["body_id_b"]]
                requested_pairs.append(
                    {"body_id_a": pair["body_id_a"], "body_id_b": pair["body_id_b"]}
                )
                expected_pairs.append(
                    {
                        **pair,
                        "source_sha256_a": body_a["source_sha256"],
                        "source_sha256_b": body_b["source_sha256"],
                    }
                )
            config_path = _write_config(
                config_root,
                {
                    "bodies": body_configs,
                    "coordinate_convention": coordinate_convention,
                    "length_unit": length_unit,
                    "pairs": requested_pairs,
                },
            )
            process = _run_contained(
                [sys.executable, "-m", "cad_runner.interference", str(config_path)],
                timeout_s=timeout_s,
                writable_paths=[config_root],
                trust_mode="trusted_codegen",
            )
            for staged in body_configs:
                staged_sha256, staged_size = _hash_file(Path(staged["source_path"]))
                if (
                    staged_sha256 != staged["source_sha256"]
                    or staged_size != staged["source_size_bytes"]
                ):
                    raise _RunnerInputError(
                        "InterferenceInputChanged",
                        f"staged body {staged['body_id']!r} changed during execution",
                    )
            return _verify_interference_facts(
                _decode_protocol(process), expected_pairs, staged_by_body
            )
    except ContainmentUnavailable as exc:
        return CadResult(
            status="containment_error",
            error_type=type(exc).__name__,
            error=_bounded_text(exc),
        )
    except (OSError, ValueError) as exc:
        return _policy_failure(exc)
