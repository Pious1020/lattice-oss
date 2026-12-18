"""Validator-facing collision, bounds, and clearance inspection for STEP geometry.

The lower-level :mod:`cad_runner.interference` protocol measures exact staged
body pairs in a contained subprocess.  This module is the additive inspection
layer used by validators once approved reference bodies have been placed in a
common, right-handed Z-up frame.  Every numeric result is expressed in mm and
is JSON serialisable without non-finite values.
"""

from __future__ import annotations

import hashlib
import math
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Any


LENGTH_UNIT = "mm"
COORDINATE_CONVENTION = "right-handed-z-up"

_AXES = ("x", "y", "z")
_STEP_SUFFIXES = {".step", ".stp"}
_MAX_ABS_COORDINATE_MM = 1_000_000.0
_MAX_FACE_COUNT = 100_000
_MAX_STEP_BYTES = 64 * 1024 * 1024
_MAX_LINEAR_TOLERANCE_MM = 1e-3
_MAX_VOLUME_TOLERANCE_MM3 = 1e-3
_DEFAULT_LINEAR_TOLERANCE_MM = 1e-7
_DEFAULT_VOLUME_TOLERANCE_MM3 = 1e-9
_POSE_KEYS = {"rotation_quat_wxyz", "translation_mm"}
_LEGACY_POSED_EXPORT_KEYS = {
    "bbox_mm",
    "center_of_mass_mm",
    "coordinate_convention",
    "is_valid",
    "length_unit",
    "path",
    "pose",
    "reimport_verified",
    "sha256",
    "size_bytes",
    "solid_count",
    "source_sha256",
    "source_size_bytes",
    "target_frame_id",
    "volume_mm3",
}
_POSED_EXPORT_KEYS = _LEGACY_POSED_EXPORT_KEYS | {
    "obb_mm",
    "solid_policy",
    "solids",
}
_POSED_SOLID_KEYS = {
    "bbox_mm",
    "body_id",
    "center_of_mass_mm",
    "is_valid",
    "solid_id",
    "source_transform_matrix_3x4",
    "topology_ordinal",
    "volume_mm3",
}


class CollisionInspectionError(ValueError):
    """Raised when an inspection request or kernel result is not trustworthy."""


class StepLoadError(CollisionInspectionError):
    """Raised when a STEP artifact cannot be safely loaded as solid geometry."""


class ReferenceProvenanceError(CollisionInspectionError):
    """Raised when a contained posed-reference export cannot be verified."""


def _finite_number(
    value: object,
    *,
    field: str,
    minimum: float | None = None,
    maximum: float | None = None,
    strictly_positive: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise CollisionInspectionError(f"{field} must be a finite number")
    result = float(value)
    if strictly_positive and result <= 0.0:
        raise CollisionInspectionError(f"{field} must be greater than zero")
    if minimum is not None and result < minimum:
        raise CollisionInspectionError(f"{field} must be at least {minimum}")
    if maximum is not None and result > maximum:
        raise CollisionInspectionError(f"{field} must be at most {maximum}")
    return result


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as source:
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                if size > _MAX_STEP_BYTES:
                    raise StepLoadError(f"STEP file exceeds the {_MAX_STEP_BYTES}-byte limit")
                digest.update(chunk)
    except StepLoadError:
        raise
    except OSError as exc:
        raise StepLoadError("STEP file cannot be read") from exc
    return digest.hexdigest(), size


def _freeze_step_file(source_path: Path, staged_path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    try:
        with source_path.open("rb") as source, staged_path.open("xb") as staged:
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                if size > _MAX_STEP_BYTES:
                    raise StepLoadError(f"STEP file exceeds the {_MAX_STEP_BYTES}-byte limit")
                digest.update(chunk)
                staged.write(chunk)
    except StepLoadError:
        raise
    except OSError as exc:
        raise StepLoadError("STEP file cannot be frozen for import") from exc
    return digest.hexdigest(), size


def _finite_vector(value: object, *, field: str, positive: bool) -> list[float]:
    if isinstance(value, Mapping):
        if set(value) != set(_AXES):
            raise CollisionInspectionError(f"{field} must have exactly x, y, and z values")
        items = [value[axis] for axis in _AXES]
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        if len(value) != 3:
            raise CollisionInspectionError(f"{field} must contain exactly three values")
        items = list(value)
    else:
        raise CollisionInspectionError(f"{field} must be a three-value sequence or x/y/z mapping")
    result = [
        _finite_number(
            item,
            field=f"{field}.{axis}",
            strictly_positive=positive,
        )
        for axis, item in zip(_AXES, items, strict=True)
    ]
    if any(abs(item) > _MAX_ABS_COORDINATE_MM for item in result):
        raise CollisionInspectionError(f"{field} exceeds the coordinate bound")
    return result


def _shape_from(value: object, *, field: str, require_solid: bool = False):
    """Return one CadQuery Shape from a Shape or Workplane-like value."""

    shape = value
    vals = getattr(value, "vals", None)
    if callable(vals):
        try:
            objects = list(vals())
        except Exception as exc:  # pragma: no cover - defensive kernel boundary
            raise CollisionInspectionError(f"{field} cannot be evaluated") from exc
        if not objects:
            raise CollisionInspectionError(f"{field} contains no geometry")
        if len(objects) == 1:
            shape = objects[0]
        else:
            try:
                import cadquery as cq

                shape = cq.Compound.makeCompound(objects)
            except Exception as exc:
                raise CollisionInspectionError(
                    f"{field} cannot be combined into one inspection shape"
                ) from exc

    required = ("BoundingBox", "isValid")
    if any(not callable(getattr(shape, name, None)) for name in required):
        raise CollisionInspectionError(f"{field} must be CadQuery geometry")
    try:
        if not shape.isValid():
            raise CollisionInspectionError(f"{field} is invalid geometry")
        bbox = shape.BoundingBox()
        bounds = (
            bbox.xmin,
            bbox.ymin,
            bbox.zmin,
            bbox.xmax,
            bbox.ymax,
            bbox.zmax,
        )
    except CollisionInspectionError:
        raise
    except Exception as exc:
        raise CollisionInspectionError(f"{field} cannot be validated") from exc
    if any(
        not math.isfinite(float(item)) or abs(float(item)) > _MAX_ABS_COORDINATE_MM
        for item in bounds
    ):
        raise CollisionInspectionError(f"{field} has invalid or out-of-range bounds")

    if require_solid:
        try:
            shape_type = str(shape.ShapeType())
            solids = list(shape.Solids())
            volume = sum(float(solid.Volume()) for solid in solids)
            faces = shape.Faces()
        except Exception as exc:
            raise CollisionInspectionError(f"{field} is not measurable solid geometry") from exc
        if (
            shape_type not in {"Solid", "CompSolid", "Compound"}
            or not solids
            or not math.isfinite(volume)
            or volume <= 0.0
        ):
            raise CollisionInspectionError(f"{field} must have positive finite volume")
        if any(not solid.isValid() for solid in solids):
            raise CollisionInspectionError(f"{field} contains an invalid solid")
        if len(faces) > _MAX_FACE_COUNT:
            raise CollisionInspectionError(f"{field} exceeds the face-count limit")
    return shape


def _import_step_shape(path: Path, *, display_name: str) -> tuple[object, int]:
    try:
        import cadquery as cq

        imported = cq.importers.importStep(str(path))
        solids = list(imported.solids().vals())
    except Exception as exc:
        raise StepLoadError(f"STEP import failed for {display_name}") from exc
    if not solids:
        raise StepLoadError("STEP import produced no solid bodies")

    validated = []
    total_faces = 0
    for index, solid in enumerate(solids):
        try:
            checked = _shape_from(solid, field=f"STEP solid {index}", require_solid=True)
            total_faces += len(checked.Faces())
        except CollisionInspectionError as exc:
            raise StepLoadError(str(exc)) from exc
        validated.append(checked)
    if total_faces > _MAX_FACE_COUNT:
        raise StepLoadError("STEP geometry exceeds the face-count limit")
    try:
        shape = validated[0] if len(validated) == 1 else cq.Compound.makeCompound(validated)
        checked = _shape_from(shape, field="STEP geometry", require_solid=True)
    except CollisionInspectionError as exc:
        raise StepLoadError(str(exc)) from exc
    except Exception as exc:  # pragma: no cover - defensive kernel boundary
        raise StepLoadError("STEP solids cannot be combined") from exc
    return checked, len(validated)


def _load_step_shape_with_provenance(
    path: str | Path,
) -> tuple[object, dict[str, Any]]:
    """Load trusted compiler output and bind it to its exact STEP bytes.

    Multi-solid compiled outputs are retained as a compound so bounds, clashes,
    and clearances cover the entire generated part rather than the first solid.
    Customer-supplied reference STEP files must first pass the existing
    contained reference-geometry admission path; this loader is for the
    compiler-owned ``raw_geometry.step`` artifact.
    """

    try:
        requested = Path(path)
    except (TypeError, ValueError) as exc:
        raise StepLoadError("STEP path must be a filesystem path") from exc
    if requested.is_symlink():
        raise StepLoadError("STEP path must not be a symlink")
    if requested.suffix.lower() not in _STEP_SUFFIXES:
        raise StepLoadError("STEP path must end in .step or .stp")
    try:
        source = requested.resolve(strict=True)
    except OSError as exc:
        raise StepLoadError(f"STEP file cannot be opened: {requested}") from exc
    if not source.is_file():
        raise StepLoadError("STEP path must identify a regular file")
    with tempfile.TemporaryDirectory(prefix="lattice-collision-step-") as temporary:
        staged = Path(temporary) / "frozen.step"
        before_sha256, before_size = _freeze_step_file(source, staged)
        if before_size <= 0:
            raise StepLoadError("STEP file is empty")
        checked, solid_count = _import_step_shape(staged, display_name=requested.name)
    after_sha256, after_size = _hash_file(source)
    if after_sha256 != before_sha256 or after_size != before_size:
        raise StepLoadError("STEP file changed during import")
    return checked, {
        "path": str(source),
        "sha256": after_sha256,
        "size_bytes": after_size,
        "solid_count": solid_count,
    }


def load_step_shape(path: str | Path):
    """Load trusted compiler-owned STEP output as validated solid geometry."""

    shape, _ = _load_step_shape_with_provenance(path)
    return shape


def _validated_pose(value: object) -> dict[str, list[float]]:
    if not isinstance(value, Mapping) or set(value) != _POSE_KEYS:
        raise CollisionInspectionError("reference pose has an invalid exact shape")
    translation = _finite_vector(value["translation_mm"], field="translation_mm", positive=False)
    raw_quaternion = value["rotation_quat_wxyz"]
    if (
        not isinstance(raw_quaternion, Sequence)
        or isinstance(raw_quaternion, (str, bytes, bytearray))
        or len(raw_quaternion) != 4
    ):
        raise CollisionInspectionError(
            "rotation_quat_wxyz must contain exactly four finite numbers"
        )
    quaternion = [
        _finite_number(item, field=f"rotation_quat_wxyz[{index}]")
        for index, item in enumerate(raw_quaternion)
    ]
    norm = math.sqrt(sum(item * item for item in quaternion))
    if abs(norm - 1.0) > 1e-6:
        raise CollisionInspectionError("rotation_quat_wxyz must be a unit quaternion")
    return {
        "translation_mm": translation,
        "rotation_quat_wxyz": quaternion,
    }


def _validated_sha256(value: object, *, field: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ReferenceProvenanceError(f"{field} must be a lowercase hexadecimal SHA-256")
    return value


def _validated_positive_int(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ReferenceProvenanceError(f"{field} must be a positive integer")
    return value


def _measure_solid_shape(shape: object) -> dict[str, Any]:
    checked = _shape_from(shape, field="posed reference shape", require_solid=True)
    solids = list(checked.Solids())
    bbox = checked.BoundingBox()
    solid_measurements = []
    for solid in solids:
        solid_bbox = solid.BoundingBox()
        transform = solid.wrapped.Location().Transformation()
        solid_measurements.append(
            {
                "volume_mm3": float(solid.Volume()),
                "bbox_mm": {
                    "min": [
                        float(solid_bbox.xmin),
                        float(solid_bbox.ymin),
                        float(solid_bbox.zmin),
                    ],
                    "max": [
                        float(solid_bbox.xmax),
                        float(solid_bbox.ymax),
                        float(solid_bbox.zmax),
                    ],
                },
                "center_of_mass_mm": [float(item) for item in solid.Center().toTuple()],
                "source_transform_matrix_3x4": [
                    [float(transform.Value(row, column)) for column in range(1, 5)]
                    for row in range(1, 4)
                ],
            }
        )
    volume = sum(solid["volume_mm3"] for solid in solid_measurements)
    center = [
        sum(solid["center_of_mass_mm"][axis] * solid["volume_mm3"] for solid in solid_measurements)
        / volume
        for axis in range(3)
    ]
    values = [
        volume,
        bbox.xmin,
        bbox.ymin,
        bbox.zmin,
        bbox.xmax,
        bbox.ymax,
        bbox.zmax,
        *center,
        *(
            value
            for solid in solid_measurements
            for value in (
                solid["volume_mm3"],
                *solid["bbox_mm"]["min"],
                *solid["bbox_mm"]["max"],
                *solid["center_of_mass_mm"],
                *(component for row in solid["source_transform_matrix_3x4"] for component in row),
            )
        ),
    ]
    if volume <= 0.0 or any(not math.isfinite(float(item)) for item in values):
        raise ReferenceProvenanceError("posed reference geometry has invalid measurements")
    return {
        "solid_count": len(solids),
        "volume_mm3": volume,
        "bbox_mm": {
            "min": [float(bbox.xmin), float(bbox.ymin), float(bbox.zmin)],
            "max": [float(bbox.xmax), float(bbox.ymax), float(bbox.zmax)],
        },
        "center_of_mass_mm": center,
        "solids": solid_measurements,
    }


def _measurements_match(claimed: dict[str, Any], measured: dict[str, Any]) -> bool:
    aggregate_matches = (
        claimed["solid_count"] == measured["solid_count"]
        and math.isclose(
            claimed["volume_mm3"],
            measured["volume_mm3"],
            rel_tol=1e-9,
            abs_tol=1e-7,
        )
        and all(
            math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-7)
            for key in ("min", "max")
            for left, right in zip(
                claimed["bbox_mm"][key],
                measured["bbox_mm"][key],
                strict=True,
            )
        )
        and all(
            math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-7)
            for left, right in zip(
                claimed["center_of_mass_mm"],
                measured["center_of_mass_mm"],
                strict=True,
            )
        )
    )
    if not aggregate_matches or "solids" not in claimed:
        return aggregate_matches
    return len(claimed["solids"]) == len(measured["solids"]) and all(
        math.isclose(
            claimed_solid["volume_mm3"],
            measured_solid["volume_mm3"],
            rel_tol=1e-9,
            abs_tol=1e-7,
        )
        and all(
            math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-7)
            for field in ("min", "max")
            for left, right in zip(
                claimed_solid["bbox_mm"][field],
                measured_solid["bbox_mm"][field],
                strict=True,
            )
        )
        and all(
            math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-7)
            for left, right in zip(
                claimed_solid["center_of_mass_mm"],
                measured_solid["center_of_mass_mm"],
                strict=True,
            )
        )
        and all(
            math.isclose(left, right, rel_tol=1e-12, abs_tol=1e-12)
            for claimed_row, measured_row in zip(
                claimed_solid["source_transform_matrix_3x4"],
                measured_solid["source_transform_matrix_3x4"],
                strict=True,
            )
            for left, right in zip(claimed_row, measured_row, strict=True)
        )
        for claimed_solid, measured_solid in zip(claimed["solids"], measured["solids"], strict=True)
    )


def _validated_bbox(value: object, *, field: str) -> dict[str, list[float]]:
    if not isinstance(value, Mapping) or set(value) != {"min", "max"}:
        raise ReferenceProvenanceError(f"{field} must have exact min and max vectors")
    result = {
        "min": _finite_vector(value["min"], field=f"{field}.min", positive=False),
        "max": _finite_vector(value["max"], field=f"{field}.max", positive=False),
    }
    if any(low > high for low, high in zip(result["min"], result["max"], strict=True)):
        raise ReferenceProvenanceError(f"{field} min must not exceed max")
    return result


def _validated_matrix(value: object, *, field: str) -> list[list[float]]:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes, bytearray))
        or len(value) != 3
    ):
        raise ReferenceProvenanceError(f"{field} must be a 3x4 matrix")
    matrix = []
    for row_index, raw_row in enumerate(value):
        if (
            not isinstance(raw_row, Sequence)
            or isinstance(raw_row, (str, bytes, bytearray))
            or len(raw_row) != 4
        ):
            raise ReferenceProvenanceError(f"{field} must be a 3x4 matrix")
        matrix.append(
            [
                _finite_number(component, field=f"{field}[{row_index}][{column}]")
                for column, component in enumerate(raw_row)
            ]
        )
    return matrix


def _validated_posed_solids(
    value: object, *, solid_count: int, source_sha256: str
) -> list[dict[str, Any]]:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes, bytearray))
        or len(value) != solid_count
    ):
        raise ReferenceProvenanceError("solids must describe every posed reference solid")
    records: list[dict[str, Any]] = []
    base_body_id: str | None = None
    for index, raw_record in enumerate(value):
        if not isinstance(raw_record, Mapping) or set(raw_record) != _POSED_SOLID_KEYS:
            raise ReferenceProvenanceError(
                "posed solid evidence has invalid exact keys or protocol shape"
            )
        body_id = raw_record["body_id"]
        suffix = f":member:{index}"
        if not isinstance(body_id, str) or not body_id.endswith(suffix):
            raise ReferenceProvenanceError(
                "posed solid body IDs must preserve deterministic topology order"
            )
        candidate_base = body_id[: -len(suffix)]
        if not candidate_base or (base_body_id is not None and candidate_base != base_body_id):
            raise ReferenceProvenanceError(
                "posed solid body IDs must share one reference body identity"
            )
        base_body_id = candidate_base
        expected_solid_id = (
            "solid-"
            + hashlib.sha256(f"{source_sha256}:{base_body_id}:{index}".encode()).hexdigest()[:20]
        )
        if raw_record["solid_id"] != expected_solid_id:
            raise ReferenceProvenanceError(
                "posed solid ID is not stable for its source and topology ordinal"
            )
        if raw_record["topology_ordinal"] != index or raw_record["is_valid"] is not True:
            raise ReferenceProvenanceError("posed solid topology ordinal or validity is invalid")
        records.append(
            {
                **dict(raw_record),
                "volume_mm3": _finite_number(
                    raw_record["volume_mm3"],
                    field=f"solids[{index}].volume_mm3",
                    strictly_positive=True,
                ),
                "bbox_mm": _validated_bbox(raw_record["bbox_mm"], field=f"solids[{index}].bbox_mm"),
                "center_of_mass_mm": _finite_vector(
                    raw_record["center_of_mass_mm"],
                    field=f"solids[{index}].center_of_mass_mm",
                    positive=False,
                ),
                "source_transform_matrix_3x4": _validated_matrix(
                    raw_record["source_transform_matrix_3x4"],
                    field=f"solids[{index}].source_transform_matrix_3x4",
                ),
            }
        )
    return records


def _validated_obb(value: object) -> dict[str, Any]:
    expected_keys = {
        "axes",
        "center_mm",
        "method",
        "method_version",
        "size_mm",
        "uncertainty_mm",
    }
    if not isinstance(value, Mapping) or set(value) != expected_keys:
        raise ReferenceProvenanceError("obb_mm has an invalid exact protocol shape")
    axes_value = value["axes"]
    if (
        not isinstance(axes_value, Sequence)
        or isinstance(axes_value, (str, bytes, bytearray))
        or len(axes_value) != 3
    ):
        raise ReferenceProvenanceError("obb_mm.axes must contain three axes")
    axes = [
        _finite_vector(axis, field=f"obb_mm.axes[{index}]", positive=False)
        for index, axis in enumerate(axes_value)
    ]
    if any(
        abs(math.sqrt(sum(component * component for component in axis)) - 1.0) > 1e-6
        for axis in axes
    ):
        raise ReferenceProvenanceError("obb_mm axes must be unit vectors")
    if any(
        abs(sum(left[i] * right[i] for i in range(3))) > 1e-6
        for left_index, left in enumerate(axes)
        for right in axes[left_index + 1 :]
    ):
        raise ReferenceProvenanceError("obb_mm axes must be orthogonal")
    method = value["method"]
    method_version = value["method_version"]
    if (
        not isinstance(method, str)
        or not method
        or not isinstance(method_version, str)
        or not method_version
    ):
        raise ReferenceProvenanceError("obb_mm method metadata must be non-empty")
    return {
        "center_mm": _finite_vector(value["center_mm"], field="obb_mm.center_mm", positive=False),
        "axes": axes,
        "size_mm": _finite_vector(value["size_mm"], field="obb_mm.size_mm", positive=True),
        "method": method,
        "method_version": method_version,
        "uncertainty_mm": _finite_number(
            value["uncertainty_mm"], field="obb_mm.uncertainty_mm", minimum=0.0
        ),
    }


def _obb_measurements_match(claimed: Mapping[str, Any], measured: Mapping[str, Any]) -> bool:
    return (
        claimed["method"] == measured["method"]
        and claimed["method_version"] == measured["method_version"]
        and math.isclose(
            claimed["uncertainty_mm"],
            measured["uncertainty_mm"],
            rel_tol=1e-12,
            abs_tol=1e-12,
        )
        and all(
            math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-7)
            for field in ("center_mm", "size_mm")
            for left, right in zip(claimed[field], measured[field], strict=True)
        )
        and all(
            math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-7)
            for claimed_axis, measured_axis in zip(claimed["axes"], measured["axes"], strict=True)
            for left, right in zip(claimed_axis, measured_axis, strict=True)
        )
    )


def _poses_match(
    left: Mapping[str, Sequence[float]],
    right: Mapping[str, Sequence[float]],
) -> bool:
    return all(
        math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12)
        for field in ("translation_mm", "rotation_quat_wxyz")
        for a, b in zip(left[field], right[field], strict=True)
    )


def load_posed_reference_export(
    posed_export: Mapping[str, Any],
    *,
    expected_target_frame_id: str,
    expected_source_sha256: str,
    expected_source_size_bytes: int,
    expected_pose: Mapping[str, Any],
) -> tuple[object, dict[str, Any]]:
    """Verify and load a contained ``run_reference_step_facts`` posed export.

    The export has already been posed exactly once by the fixed contained
    reference driver.  This adapter revalidates its bytes, frame ownership,
    convention, and measured geometry against source identity and pose values
    independently supplied by the trusted validator.  It never infers or
    reapplies a pose.
    """

    if not isinstance(posed_export, Mapping):
        raise ReferenceProvenanceError(
            "posed reference export has invalid exact keys or protocol shape"
        )
    export_keys = set(posed_export)
    is_legacy_export = export_keys == _LEGACY_POSED_EXPORT_KEYS
    is_all_solid_export = export_keys == _POSED_EXPORT_KEYS
    if not is_legacy_export and not is_all_solid_export:
        raise ReferenceProvenanceError(
            "posed reference export has invalid exact keys or protocol shape"
        )
    if not isinstance(expected_target_frame_id, str) or not expected_target_frame_id:
        raise ReferenceProvenanceError("expected_target_frame_id must be a non-empty string")
    target_frame_id = posed_export["target_frame_id"]
    if target_frame_id != expected_target_frame_id:
        raise ReferenceProvenanceError(
            "posed reference target frame does not match the inspection frame"
        )
    if (
        posed_export["length_unit"] != LENGTH_UNIT
        or posed_export["coordinate_convention"] != COORDINATE_CONVENTION
    ):
        raise ReferenceProvenanceError(
            "posed reference length_unit/coordinate_convention must be mm/right-handed-z-up"
        )
    if posed_export["is_valid"] is not True or posed_export["reimport_verified"] is not True:
        raise ReferenceProvenanceError(
            "posed reference export lacks validity and re-import evidence"
        )

    raw_path = posed_export["path"]
    if not isinstance(raw_path, str) or not raw_path:
        raise ReferenceProvenanceError("posed reference path must be non-empty")
    path = Path(raw_path)
    if not path.is_absolute():
        raise ReferenceProvenanceError("posed reference path must be absolute")
    claimed_sha256 = _validated_sha256(posed_export["sha256"], field="sha256")
    claimed_size = _validated_positive_int(posed_export["size_bytes"], field="size_bytes")
    source_sha256 = _validated_sha256(posed_export["source_sha256"], field="source_sha256")
    source_size = _validated_positive_int(
        posed_export["source_size_bytes"], field="source_size_bytes"
    )
    expected_source_hash = _validated_sha256(expected_source_sha256, field="expected_source_sha256")
    expected_source_size = _validated_positive_int(
        expected_source_size_bytes, field="expected_source_size_bytes"
    )
    if source_sha256 != expected_source_hash or source_size != expected_source_size:
        raise ReferenceProvenanceError(
            "posed reference source identity does not match expected provenance"
        )
    solid_count = _validated_positive_int(posed_export["solid_count"], field="solid_count")
    if is_legacy_export and solid_count != 1:
        raise ReferenceProvenanceError("legacy posed reference solid_count must be exactly one")
    try:
        pose = _validated_pose(posed_export["pose"])
        normalised_expected_pose = _validated_pose(expected_pose)
        if not _poses_match(pose, normalised_expected_pose):
            raise ReferenceProvenanceError(
                "posed reference pose does not match the expected transform"
            )
        volume = _finite_number(
            posed_export["volume_mm3"],
            field="volume_mm3",
            strictly_positive=True,
        )
        bbox = _validated_bbox(posed_export["bbox_mm"], field="bbox_mm")
        center = _finite_vector(
            posed_export["center_of_mass_mm"],
            field="center_of_mass_mm",
            positive=False,
        )
        solids = None
        obb = None
        if is_all_solid_export:
            if posed_export["solid_policy"] != "all_relevant_solids":
                raise ReferenceProvenanceError(
                    "posed reference solid_policy must preserve all relevant solids"
                )
            solids = _validated_posed_solids(
                posed_export["solids"],
                solid_count=solid_count,
                source_sha256=source_sha256,
            )
            obb = _validated_obb(posed_export["obb_mm"])
    except ReferenceProvenanceError:
        raise
    except CollisionInspectionError as exc:
        raise ReferenceProvenanceError(str(exc)) from exc

    try:
        shape, loaded = _load_step_shape_with_provenance(path)
    except CollisionInspectionError as exc:
        raise ReferenceProvenanceError(f"posed reference STEP cannot be loaded: {exc}") from exc
    if (
        loaded["sha256"] != claimed_sha256
        or loaded["size_bytes"] != claimed_size
        or loaded["solid_count"] != solid_count
    ):
        raise ReferenceProvenanceError(
            "posed reference STEP does not match its hash, size, or solid-count evidence"
        )
    try:
        measured = _measure_solid_shape(shape)
    except CollisionInspectionError as exc:
        raise ReferenceProvenanceError(str(exc)) from exc
    claimed_measurements = {
        "solid_count": solid_count,
        "volume_mm3": volume,
        "bbox_mm": bbox,
        "center_of_mass_mm": center,
    }
    if solids is not None:
        claimed_measurements["solids"] = solids
    if not _measurements_match(claimed_measurements, measured):
        raise ReferenceProvenanceError(
            "posed reference STEP does not match its claimed measurements"
        )
    if obb is not None:
        try:
            from cad_runner.step_measurements import measure_oriented_bounding_box

            measured_obb = measure_oriented_bounding_box(shape)
        except Exception as exc:
            raise ReferenceProvenanceError(
                "posed reference oriented bounds cannot be independently measured"
            ) from exc
        if not _obb_measurements_match(obb, measured_obb):
            raise ReferenceProvenanceError(
                "posed reference STEP does not match its claimed oriented bounds"
            )
    provenance = {
        **dict(posed_export),
        "path": loaded["path"],
        "pose": pose,
        "source_sha256": source_sha256,
        "source_size_bytes": source_size,
        **claimed_measurements,
    }
    if obb is not None:
        provenance["obb_mm"] = obb
    return shape, provenance


def classify_faces(shape: object) -> list[dict[str, Any]]:
    """Return deterministic face type, area, center, and normal measurements."""

    checked = _shape_from(shape, field="shape")
    try:
        faces = list(checked.Faces())
    except Exception as exc:
        raise CollisionInspectionError("shape faces cannot be classified") from exc
    if len(faces) > _MAX_FACE_COUNT:
        raise CollisionInspectionError("shape exceeds the face-count limit")

    classified: list[dict[str, Any]] = []
    for source_index, face in enumerate(faces):
        try:
            geometry_type = str(face.geomType())
            area = float(face.Area())
            center = [float(item) for item in face.Center().toTuple()]
            normal = [float(item) for item in face.normalAt().toTuple()]
        except Exception as exc:
            raise CollisionInspectionError(f"face {source_index} cannot be classified") from exc
        values = [area, *center, *normal]
        if area < 0.0 or any(not math.isfinite(item) for item in values):
            raise CollisionInspectionError(f"face {source_index} has non-finite measurements")
        normal_magnitude = math.sqrt(sum(item * item for item in normal))
        if normal_magnitude <= 1e-12:
            raise CollisionInspectionError(f"face {source_index} has an invalid zero normal")
        normal = [item / normal_magnitude for item in normal]
        classified.append(
            {
                "index": source_index,
                "geometry_type": geometry_type,
                "area_mm2": area,
                "center_mm": center,
                "normal": normal,
                "normal_sample": "face.normalAt-default-parametric-location",
            }
        )
    classified.sort(
        key=lambda item: (
            item["geometry_type"],
            *item["center_mm"],
            item["area_mm2"],
            *item["normal"],
        )
    )
    for index, item in enumerate(classified):
        item["index"] = index
    return classified


def audit_bounding_box(
    shape: object,
    max_dimensions_mm: Sequence[float] | Mapping[str, float],
    tolerance_mm: float = _DEFAULT_LINEAR_TOLERANCE_MM,
) -> dict[str, Any]:
    """Verify the overall AABB dimensions against explicit x/y/z limits."""

    checked = _shape_from(shape, field="generated shape", require_solid=True)
    limits = _finite_vector(max_dimensions_mm, field="max_dimensions_mm", positive=True)
    tolerance = _finite_number(
        tolerance_mm,
        field="tolerance_mm",
        minimum=0.0,
        maximum=_MAX_LINEAR_TOLERANCE_MM,
    )
    bbox = checked.BoundingBox()
    measured = [float(bbox.xlen), float(bbox.ylen), float(bbox.zlen)]
    if any(not math.isfinite(item) or item < 0.0 for item in measured):
        raise CollisionInspectionError("bounding-box dimensions are invalid")
    exceeded = [
        axis
        for axis, actual, maximum in zip(_AXES, measured, limits, strict=True)
        if actual > maximum + tolerance
    ]
    excess = [max(0.0, actual - maximum) for actual, maximum in zip(measured, limits, strict=True)]
    margin = [maximum - actual for actual, maximum in zip(measured, limits, strict=True)]
    effective_margin = [
        maximum + tolerance - actual for actual, maximum in zip(measured, limits, strict=True)
    ]
    tolerance_accepted_axes = [
        axis
        for axis, actual, maximum in zip(_AXES, measured, limits, strict=True)
        if maximum < actual <= maximum + tolerance
    ]
    return {
        "ok": not exceeded,
        "length_unit": LENGTH_UNIT,
        "coordinate_convention": COORDINATE_CONVENTION,
        "measured_dimensions_mm": measured,
        "max_dimensions_mm": limits,
        "margin_mm": margin,
        "effective_margin_mm": effective_margin,
        "excess_mm": excess,
        "exceeded_axes": exceeded,
        "tolerance_accepted_axes": tolerance_accepted_axes,
        "bounds_mm": {
            "min": [float(bbox.xmin), float(bbox.ymin), float(bbox.zmin)],
            "max": [float(bbox.xmax), float(bbox.ymax), float(bbox.zmax)],
        },
        "tolerance_mm": tolerance,
    }


def _normalise_named_shapes(
    values: object,
    *,
    field: str,
) -> list[tuple[str, object, Mapping[str, Any] | None]]:
    records: list[tuple[str, object, Mapping[str, Any] | None]] = []
    if isinstance(values, Mapping):
        iterable = []
        for identifier, raw in values.items():
            metadata = raw if isinstance(raw, Mapping) and "shape" in raw else None
            shape = metadata["shape"] if metadata is not None else raw
            iterable.append((identifier, shape, metadata))
    elif isinstance(values, Sequence) and not isinstance(values, (str, bytes, bytearray)):
        iterable = []
        for index, raw in enumerate(values):
            if not isinstance(raw, Mapping) or "shape" not in raw:
                raise CollisionInspectionError(
                    f"{field}[{index}] must be a mapping containing shape"
                )
            identifier = raw.get("id", raw.get("zone_id", raw.get("target_id")))
            iterable.append((identifier, raw["shape"], raw))
    else:
        raise CollisionInspectionError(f"{field} must be a mapping or sequence")

    seen: set[str] = set()
    for identifier, shape, metadata in iterable:
        if not isinstance(identifier, str) or not identifier:
            raise CollisionInspectionError(f"{field} identifiers must be non-empty strings")
        if identifier in seen:
            raise CollisionInspectionError(f"{field} contains duplicate id {identifier!r}")
        seen.add(identifier)
        records.append((identifier, shape, metadata))
    if not records:
        raise CollisionInspectionError(f"{field} must not be empty")
    records.sort(key=lambda record: record[0])
    return records


def _snapshot_value(value: Any) -> Any:
    if callable(getattr(value, "BoundingBox", None)) or callable(getattr(value, "vals", None)):
        geometry = _shape_from(value, field="configured reference shape")
        copy_method = getattr(geometry, "copy", None)
        if not callable(copy_method):
            raise CollisionInspectionError("configured reference geometry cannot be snapshotted")
        try:
            copied = copy_method()
        except Exception as exc:
            raise CollisionInspectionError(
                "configured reference geometry cannot be snapshotted"
            ) from exc
        return _shape_from(copied, field="snapshotted reference shape")
    if isinstance(value, Mapping):
        return MappingProxyType({key: _snapshot_value(item) for key, item in value.items()})
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return tuple(_snapshot_value(item) for item in value)
    return value


def _snapshot_named_shapes(values: object, *, field: str) -> tuple[Mapping[str, Any], ...]:
    snapshots: list[Mapping[str, Any]] = []
    for identifier, shape, metadata in _normalise_named_shapes(values, field=field):
        snapshot = dict(metadata) if metadata is not None else {}
        for alias in ("id", "zone_id", "target_id"):
            snapshot.pop(alias, None)
        snapshot["id"] = identifier
        snapshot["shape"] = shape
        snapshots.append(_snapshot_value(snapshot))
    return tuple(snapshots)


def _validate_reference_frames(
    values: object,
    *,
    field: str,
    expected_target_frame_id: str | None,
) -> None:
    declared_frames: set[str] = set()
    for identifier, _, metadata in _normalise_named_shapes(values, field=field):
        if metadata is None or "target_frame_id" not in metadata:
            if expected_target_frame_id is not None:
                raise CollisionInspectionError(
                    f"{field} {identifier!r} must declare target_frame_id"
                )
            continue
        frame = metadata["target_frame_id"]
        if not isinstance(frame, str) or not frame:
            raise CollisionInspectionError(
                f"{field} {identifier!r} target_frame_id must be non-empty"
            )
        declared_frames.add(frame)
    if declared_frames and expected_target_frame_id is None:
        raise CollisionInspectionError(
            f"{field} declares frames but inspection target_frame_id is absent"
        )
    if expected_target_frame_id is not None and any(
        frame != expected_target_frame_id for frame in declared_frames
    ):
        raise CollisionInspectionError(f"{field} target frame does not match the inspection frame")


def _intersection_bounds(shape: object) -> dict[str, list[float]]:
    checked = _shape_from(shape, field="clash intersection", require_solid=True)
    boxes = [solid.BoundingBox() for solid in checked.Solids()]
    bounds = {
        "min": [
            min(float(box.xmin) for box in boxes),
            min(float(box.ymin) for box in boxes),
            min(float(box.zmin) for box in boxes),
        ],
        "max": [
            max(float(box.xmax) for box in boxes),
            max(float(box.ymax) for box in boxes),
            max(float(box.zmax) for box in boxes),
        ],
    }
    if any(
        not math.isfinite(value) or abs(value) > _MAX_ABS_COORDINATE_MM
        for values in bounds.values()
        for value in values
    ):
        raise CollisionInspectionError("clash intersection has invalid bounds")
    return bounds


def _bounding_boxes_overlap(left: object, right: object) -> bool:
    left_box = left.BoundingBox()
    right_box = right.BoundingBox()
    tolerance = _DEFAULT_LINEAR_TOLERANCE_MM
    return not (
        left_box.xmax < right_box.xmin - tolerance
        or right_box.xmax < left_box.xmin - tolerance
        or left_box.ymax < right_box.ymin - tolerance
        or right_box.ymax < left_box.ymin - tolerance
        or left_box.zmax < right_box.zmin - tolerance
        or right_box.zmax < left_box.zmin - tolerance
    )


def _aabb_separation_lower_bound_mm(left: object, right: object) -> float:
    left_box = left.BoundingBox()
    right_box = right.BoundingBox()

    def axis_gap(left_min: float, left_max: float, right_min: float, right_max: float) -> float:
        return max(0.0, right_min - left_max, left_min - right_max)

    gaps = (
        axis_gap(left_box.xmin, left_box.xmax, right_box.xmin, right_box.xmax),
        axis_gap(left_box.ymin, left_box.ymax, right_box.ymin, right_box.ymax),
        axis_gap(left_box.zmin, left_box.zmax, right_box.zmin, right_box.zmax),
    )
    lower_bound = math.sqrt(sum(gap * gap for gap in gaps))
    if not math.isfinite(lower_bound) or lower_bound < 0.0:
        raise CollisionInspectionError("AABB separation lower bound is invalid")
    return lower_bound


def check_forbidden_zone_clashes(
    shape: object,
    forbidden_zones: object,
    volume_tolerance_mm3: float = _DEFAULT_VOLUME_TOLERANCE_MM3,
) -> dict[str, Any]:
    """Boolean-intersect a generated shape with every named forbidden zone."""

    generated = _shape_from(shape, field="generated shape", require_solid=True)
    tolerance = _finite_number(
        volume_tolerance_mm3,
        field="volume_tolerance_mm3",
        minimum=0.0,
        maximum=_MAX_VOLUME_TOLERANCE_MM3,
    )
    zones = _normalise_named_shapes(forbidden_zones, field="forbidden_zones")
    clashes: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    checked_zone_ids: list[str] = []
    contact_zone_ids: list[str] = []
    subthreshold_overlap_zone_ids: list[str] = []
    for zone_id, raw_zone, _ in zones:
        zone = _shape_from(raw_zone, field=f"forbidden zone {zone_id!r}", require_solid=True)
        broad_phase = "exact_boolean"
        common = None
        if not _bounding_boxes_overlap(generated, zone):
            broad_phase = "disjoint_aabb"
            volume = 0.0
        else:
            try:
                common = generated.intersect(zone)
                volume = float(common.Volume()) if common is not None else 0.0
            except Exception as exc:
                raise CollisionInspectionError(
                    f"boolean intersection failed for forbidden zone {zone_id!r}"
                ) from exc
        if not math.isfinite(volume) or volume < 0.0:
            raise CollisionInspectionError(
                f"boolean intersection returned invalid volume for {zone_id!r}"
            )
        checked_zone_ids.append(zone_id)
        is_clash = volume > 0.0
        is_subthreshold_overlap = 0.0 < volume <= tolerance
        minimum_distance = (
            None
            if broad_phase == "disjoint_aabb"
            else 0.0
            if is_clash
            else shape_distance_mm(generated, zone)
        )
        is_contact = volume == 0.0 and broad_phase == "exact_boolean" and minimum_distance == 0.0
        if is_contact:
            contact_zone_ids.append(zone_id)
        if is_subthreshold_overlap:
            subthreshold_overlap_zone_ids.append(zone_id)
        record = {
            "zone_id": zone_id,
            "ok": not is_clash,
            "intersection_volume_mm3": volume,
            "intersection_bounds_mm": (_intersection_bounds(common) if is_clash else None),
            "contact_only": is_contact,
            "subthreshold_overlap": is_subthreshold_overlap,
            "minimum_distance_mm": minimum_distance,
            "aabb_separation_lower_bound_mm": _aabb_separation_lower_bound_mm(generated, zone),
            "broad_phase": broad_phase,
        }
        results.append(record)
        if is_clash:
            clashes.append(record.copy())
    return {
        "ok": not clashes,
        "has_clashes": bool(clashes),
        "length_unit": LENGTH_UNIT,
        "coordinate_convention": COORDINATE_CONVENTION,
        "checked_zone_ids": checked_zone_ids,
        "contact_zone_ids": contact_zone_ids,
        "subthreshold_overlap_zone_ids": subthreshold_overlap_zone_ids,
        "has_subthreshold_overlaps": bool(subthreshold_overlap_zone_ids),
        "clash_count": len(clashes),
        "volume_tolerance_mm3": tolerance,
        "contact_tolerance_mm": 0.0,
        "contact_semantics": (
            "positive-volume-overlap-is-clash; zero-volume-zero-distance-is-contact"
        ),
        "results": results,
        "clashes": clashes,
    }


def shape_distance_mm(shape_a: object, shape_b: object) -> float:
    """Measure the exact minimum separation between two validated shapes."""

    left = _shape_from(shape_a, field="shape_a")
    right = _shape_from(shape_b, field="shape_b")
    try:
        distance = float(left.distance(right))
    except Exception as exc:
        raise CollisionInspectionError("shape distance calculation failed") from exc
    if not math.isfinite(distance) or distance < -_DEFAULT_LINEAR_TOLERANCE_MM:
        raise CollisionInspectionError("shape distance calculation returned an invalid value")
    return max(0.0, distance)


def audit_clearances(
    shape: object,
    clearance_targets: object,
    minimum_clearance_mm: float | None = None,
    *,
    tolerance_mm: float = _DEFAULT_LINEAR_TOLERANCE_MM,
) -> dict[str, Any]:
    """Check named component/wall targets against required minimum separation.

    A common ``minimum_clearance_mm`` may be supplied for raw named shapes.
    Individual targets may override it using a mapping containing ``shape``
    and ``minimum_clearance_mm``.
    """

    generated = _shape_from(shape, field="generated shape", require_solid=True)
    common_minimum = (
        None
        if minimum_clearance_mm is None
        else _finite_number(
            minimum_clearance_mm,
            field="minimum_clearance_mm",
            maximum=_MAX_ABS_COORDINATE_MM,
            strictly_positive=True,
        )
    )
    tolerance = _finite_number(
        tolerance_mm,
        field="tolerance_mm",
        minimum=0.0,
        maximum=_MAX_LINEAR_TOLERANCE_MM,
    )
    targets = _normalise_named_shapes(clearance_targets, field="clearance_targets")
    results: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    for target_id, raw_target, metadata in targets:
        target = _shape_from(raw_target, field=f"clearance target {target_id!r}")
        raw_minimum = (
            metadata.get("minimum_clearance_mm")
            if metadata is not None and "minimum_clearance_mm" in metadata
            else common_minimum
        )
        if raw_minimum is None:
            raise CollisionInspectionError(
                f"clearance target {target_id!r} has no minimum_clearance_mm"
            )
        required = _finite_number(
            raw_minimum,
            field=f"clearance target {target_id!r} minimum_clearance_mm",
            maximum=_MAX_ABS_COORDINATE_MM,
            strictly_positive=True,
        )
        if tolerance >= required:
            raise CollisionInspectionError(
                f"clearance tolerance must be smaller than the minimum for {target_id!r}"
            )
        measured = shape_distance_mm(generated, target)
        ok = measured + tolerance >= required
        raw_margin = measured - required
        record = {
            "target_id": target_id,
            "ok": ok,
            "measured_clearance_mm": measured,
            "minimum_clearance_mm": required,
            "margin_mm": raw_margin,
            "effective_margin_mm": raw_margin + tolerance,
            "tolerance_accepted": ok and raw_margin < 0.0,
            "deficit_mm": max(0.0, required - measured),
        }
        results.append(record)
        if not ok:
            violations.append(record.copy())
    return {
        "ok": not violations,
        "length_unit": LENGTH_UNIT,
        "coordinate_convention": COORDINATE_CONVENTION,
        "tolerance_mm": tolerance,
        "checked_target_ids": [record["target_id"] for record in results],
        "violation_count": len(violations),
        "results": results,
        "violations": violations,
    }


def inspect_geometry(
    shape: object,
    *,
    max_dimensions_mm: Sequence[float] | Mapping[str, float] | None = None,
    forbidden_zones: object | None = None,
    clearance_targets: object | None = None,
    minimum_clearance_mm: float | None = None,
    tolerance_mm: float = _DEFAULT_LINEAR_TOLERANCE_MM,
    volume_tolerance_mm3: float = _DEFAULT_VOLUME_TOLERANCE_MM3,
    include_face_classification: bool = False,
    target_frame_id: str | None = None,
) -> dict[str, Any]:
    """Combine requested bounds, clash, and clearance checks into one report."""

    if not isinstance(include_face_classification, bool):
        raise CollisionInspectionError("include_face_classification must be boolean")
    if target_frame_id is not None and (
        not isinstance(target_frame_id, str) or not target_frame_id
    ):
        raise CollisionInspectionError("target_frame_id must be a non-empty string")
    if forbidden_zones is not None:
        _validate_reference_frames(
            forbidden_zones,
            field="forbidden_zones",
            expected_target_frame_id=target_frame_id,
        )
    if clearance_targets is not None:
        _validate_reference_frames(
            clearance_targets,
            field="clearance_targets",
            expected_target_frame_id=target_frame_id,
        )
    generated = _shape_from(shape, field="generated shape", require_solid=True)
    bounds = (
        None
        if max_dimensions_mm is None
        else audit_bounding_box(generated, max_dimensions_mm, tolerance_mm)
    )
    clashes = (
        None
        if forbidden_zones is None
        else check_forbidden_zone_clashes(generated, forbidden_zones, volume_tolerance_mm3)
    )
    clearances = (
        None
        if clearance_targets is None
        else audit_clearances(
            generated,
            clearance_targets,
            minimum_clearance_mm,
            tolerance_mm=tolerance_mm,
        )
    )
    requested = [report for report in (bounds, clashes, clearances) if report is not None]
    if not requested:
        raise CollisionInspectionError(
            "collision inspection requires bounds, forbidden zones, or clearance targets"
        )
    ok = all(report["ok"] for report in requested)
    requested_checks = [
        name
        for name, report in (
            ("bounding_box", bounds),
            ("clashes", clashes),
            ("clearances", clearances),
        )
        if report is not None
    ]
    return {
        "kind": "collision_inspection",
        "status": "pass" if ok else "fail",
        "ok": ok,
        "length_unit": LENGTH_UNIT,
        "coordinate_convention": COORDINATE_CONVENTION,
        "target_frame_id": target_frame_id,
        "requested_checks": requested_checks,
        "summary": {
            "requested_check_count": len(requested_checks),
            "failed_check_count": sum(not report["ok"] for report in requested),
            "clash_count": 0 if clashes is None else clashes["clash_count"],
            "clearance_violation_count": (
                0 if clearances is None else clearances["violation_count"]
            ),
        },
        "bounding_box": bounds,
        "clashes": clashes,
        "clearances": clearances,
        "faces": classify_faces(generated) if include_face_classification else None,
    }


def inspect_step(
    step_path: str | Path,
    **inspection: Any,
) -> dict[str, Any]:
    """Load ``raw_geometry.step`` (or another STEP path) and inspect it."""

    shape, provenance = _load_step_shape_with_provenance(step_path)
    report = inspect_geometry(shape, **inspection)
    final_sha256, final_size = _hash_file(Path(provenance["path"]))
    if final_sha256 != provenance["sha256"] or final_size != provenance["size_bytes"]:
        raise StepLoadError("STEP file changed during collision inspection")
    report["source_step"] = str(Path(step_path))
    report["source_provenance"] = provenance
    return report


inspect_raw_geometry = inspect_step


class CollisionInspector:
    """Snapshotted inspection configuration for validator integration."""

    def __init__(
        self,
        *,
        max_dimensions_mm: Sequence[float] | Mapping[str, float] | None = None,
        forbidden_zones: object | None = None,
        clearance_targets: object | None = None,
        minimum_clearance_mm: float | None = None,
        tolerance_mm: float = _DEFAULT_LINEAR_TOLERANCE_MM,
        volume_tolerance_mm3: float = _DEFAULT_VOLUME_TOLERANCE_MM3,
        include_face_classification: bool = False,
        target_frame_id: str | None = None,
    ) -> None:
        if max_dimensions_mm is None and forbidden_zones is None and clearance_targets is None:
            raise CollisionInspectionError(
                "CollisionInspector requires at least one physical audit"
            )
        if not isinstance(include_face_classification, bool):
            raise CollisionInspectionError("include_face_classification must be boolean")
        if target_frame_id is not None and (
            not isinstance(target_frame_id, str) or not target_frame_id
        ):
            raise CollisionInspectionError("target_frame_id must be a non-empty string")
        dimensions = (
            None
            if max_dimensions_mm is None
            else tuple(
                _finite_vector(
                    max_dimensions_mm,
                    field="max_dimensions_mm",
                    positive=True,
                )
            )
        )
        frozen_zones = (
            None
            if forbidden_zones is None
            else _snapshot_named_shapes(forbidden_zones, field="forbidden_zones")
        )
        frozen_targets = (
            None
            if clearance_targets is None
            else _snapshot_named_shapes(clearance_targets, field="clearance_targets")
        )
        tolerance = _finite_number(
            tolerance_mm,
            field="tolerance_mm",
            minimum=0.0,
            maximum=_MAX_LINEAR_TOLERANCE_MM,
        )
        volume_tolerance = _finite_number(
            volume_tolerance_mm3,
            field="volume_tolerance_mm3",
            minimum=0.0,
            maximum=_MAX_VOLUME_TOLERANCE_MM3,
        )
        common_minimum = (
            None
            if minimum_clearance_mm is None
            else _finite_number(
                minimum_clearance_mm,
                field="minimum_clearance_mm",
                maximum=_MAX_ABS_COORDINATE_MM,
                strictly_positive=True,
            )
        )
        if frozen_targets is not None:
            normalised_targets: list[dict[str, Any]] = []
            for target in frozen_targets:
                snapshot = dict(target)
                raw_minimum = snapshot.get("minimum_clearance_mm", common_minimum)
                if raw_minimum is None:
                    raise CollisionInspectionError(
                        f"clearance target {snapshot['id']!r} has no minimum_clearance_mm"
                    )
                required = _finite_number(
                    raw_minimum,
                    field=(f"clearance target {snapshot['id']!r} minimum_clearance_mm"),
                    maximum=_MAX_ABS_COORDINATE_MM,
                    strictly_positive=True,
                )
                if tolerance >= required:
                    raise CollisionInspectionError(
                        "clearance tolerance must be smaller than every minimum"
                    )
                snapshot["minimum_clearance_mm"] = required
                normalised_targets.append(snapshot)
            frozen_targets = _snapshot_value(normalised_targets)
        if frozen_zones is not None:
            _validate_reference_frames(
                frozen_zones,
                field="forbidden_zones",
                expected_target_frame_id=target_frame_id,
            )
        if frozen_targets is not None:
            _validate_reference_frames(
                frozen_targets,
                field="clearance_targets",
                expected_target_frame_id=target_frame_id,
            )
        self._inspection = MappingProxyType(
            {
                "max_dimensions_mm": dimensions,
                "forbidden_zones": frozen_zones,
                "clearance_targets": frozen_targets,
                "minimum_clearance_mm": common_minimum,
                "tolerance_mm": tolerance,
                "volume_tolerance_mm3": volume_tolerance,
                "include_face_classification": include_face_classification,
                "target_frame_id": target_frame_id,
            }
        )

    def inspect_geometry(self, shape: object) -> dict[str, Any]:
        return inspect_geometry(shape, **self._inspection)

    def inspect_step(self, step_path: str | Path) -> dict[str, Any]:
        return inspect_step(step_path, **self._inspection)


__all__ = [
    "COORDINATE_CONVENTION",
    "LENGTH_UNIT",
    "CollisionInspectionError",
    "CollisionInspector",
    "ReferenceProvenanceError",
    "StepLoadError",
    "audit_bounding_box",
    "audit_clearances",
    "check_forbidden_zone_clashes",
    "classify_faces",
    "inspect_geometry",
    "inspect_raw_geometry",
    "inspect_step",
    "load_posed_reference_export",
    "load_step_shape",
    "shape_distance_mm",
]
