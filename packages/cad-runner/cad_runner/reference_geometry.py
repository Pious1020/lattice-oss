"""Trusted fixed driver for measuring one approved STEP reference body.

The parent runner stages and hashes the customer bytes before invoking this
module through the shared containment boundary.  This module never accepts
Python source and never infers a datum: the source-to-target pose is an exact,
required part of the request protocol.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import traceback
from pathlib import Path


_CONFIG_KEYS = {
    "artifact_id",
    "body_id",
    "coordinate_convention",
    "hole_probes",
    "length_unit",
    "pose",
    "posed_export_path",
    "source_datum_id",
    "source_path",
    "source_sha256",
    "source_size_bytes",
    "target_frame_id",
    "transform_id",
}
_POSE_KEYS = {"rotation_quat_wxyz", "translation_mm"}
_MAX_FACE_COUNT = 100_000
_MAX_HOLE_PROBES = 256
_MAX_ABS_COORDINATE_MM = 1_000_000.0


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _finite_vector(value: object, *, length: int, name: str) -> list[float]:
    if (
        not isinstance(value, list)
        or len(value) != length
        or any(
            isinstance(item, bool)
            or not isinstance(item, (int, float))
            or not math.isfinite(item)
            for item in value
        )
    ):
        raise ValueError(f"{name} must contain exactly {length} finite numbers")
    result = [float(item) for item in value]
    if any(abs(item) > _MAX_ABS_COORDINATE_MM for item in result):
        raise ValueError(f"{name} exceeds the coordinate bound")
    return result


def _location_from_pose(pose: object):
    import cadquery as cq

    if not isinstance(pose, dict) or set(pose) != _POSE_KEYS:
        raise ValueError("reference pose has an invalid protocol shape")
    translation = _finite_vector(
        pose["translation_mm"], length=3, name="translation_mm"
    )
    quaternion = _finite_vector(
        pose["rotation_quat_wxyz"], length=4, name="rotation_quat_wxyz"
    )
    norm = math.sqrt(sum(item * item for item in quaternion))
    if abs(norm - 1.0) > 1e-6:
        raise ValueError("rotation_quat_wxyz must be a unit quaternion")
    w, x, y, z = quaternion
    w = max(-1.0, min(1.0, w))
    angle_deg = math.degrees(2.0 * math.acos(w))
    scale = math.sqrt(max(0.0, 1.0 - w * w))
    axis = (1.0, 0.0, 0.0) if scale < 1e-9 else (x / scale, y / scale, z / scale)
    return cq.Location(cq.Vector(*translation), cq.Vector(*axis), angle_deg)


def _load_config(path: Path) -> dict:
    if path.is_symlink():
        raise ValueError("reference config must not be a symlink")
    payload = json.loads(path.resolve(strict=True).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or set(payload) != _CONFIG_KEYS:
        raise ValueError("reference config has an invalid protocol shape")
    for key in (
        "artifact_id",
        "body_id",
        "source_datum_id",
        "source_sha256",
        "target_frame_id",
        "transform_id",
    ):
        if not isinstance(payload[key], str) or not payload[key]:
            raise ValueError(f"reference config field {key} must be non-empty")
    if payload["length_unit"] != "mm":
        raise ValueError("reference geometry length_unit must be 'mm'")
    if payload["coordinate_convention"] != "right-handed-z-up":
        raise ValueError(
            "reference geometry coordinate_convention must be 'right-handed-z-up'"
        )
    if (
        isinstance(payload["source_size_bytes"], bool)
        or not isinstance(payload["source_size_bytes"], int)
        or payload["source_size_bytes"] <= 0
    ):
        raise ValueError("source_size_bytes must be a positive integer")
    export_path = payload["posed_export_path"]
    if export_path is not None and (
        not isinstance(export_path, str) or not export_path
    ):
        raise ValueError("posed_export_path must be null or a non-empty path")
    hole_probes = payload["hole_probes"]
    if (
        not isinstance(hole_probes, list)
        or len(hole_probes) > _MAX_HOLE_PROBES
        or any(not isinstance(probe, dict) for probe in hole_probes)
    ):
        raise ValueError("hole_probes must be a bounded list of objects")
    if hole_probes and export_path is None:
        raise ValueError("reference hole probes require a posed STEP export")
    _location_from_pose(payload["pose"])
    return payload


def _transform_matrix(solid) -> list[list[float]]:
    transform = solid.wrapped.Location().Transformation()
    matrix = [
        [float(transform.Value(row, column)) for column in range(1, 5)]
        for row in range(1, 4)
    ]
    if any(not math.isfinite(value) for row in matrix for value in row):
        raise ValueError("reference solid transform is not finite")
    return matrix


def _solid_measurements(shape, *, source_sha256: str, body_id: str) -> dict:
    from cad_runner.step_measurements import measure_oriented_bounding_box

    solids = shape.Solids()
    if not isinstance(solids, list) or not solids:
        raise ValueError("approved reference STEP contains no solid bodies")
    records = []
    total_faces = 0
    for index, solid in enumerate(solids):
        if not solid.isValid():
            raise ValueError("approved reference STEP contains an invalid solid")
        total_faces += len(solid.Faces())
        if total_faces > _MAX_FACE_COUNT:
            raise ValueError("approved reference STEP exceeds the face-count limit")
        volume = float(solid.Volume())
        if not math.isfinite(volume) or volume <= 0.0:
            raise ValueError("approved reference STEP must have positive finite volume")
        bbox = solid.BoundingBox()
        bounds = [bbox.xmin, bbox.ymin, bbox.zmin, bbox.xmax, bbox.ymax, bbox.zmax]
        center = [float(value) for value in solid.Center().toTuple()]
        if any(
            not math.isfinite(value) or abs(value) > _MAX_ABS_COORDINATE_MM
            for value in [*bounds, *center]
        ):
            raise ValueError(
                "posed reference STEP measurement is invalid or out of bounds"
            )
        stable_seed = f"{source_sha256}:{body_id}:{index}"
        records.append(
            {
                "solid_id": f"solid-{hashlib.sha256(stable_seed.encode()).hexdigest()[:20]}",
                "body_id": f"{body_id}:member:{index}",
                "topology_ordinal": index,
                "source_transform_matrix_3x4": _transform_matrix(solid),
                "volume_mm3": volume,
                "bbox_mm": {
                    "min": [bbox.xmin, bbox.ymin, bbox.zmin],
                    "max": [bbox.xmax, bbox.ymax, bbox.zmax],
                },
                "center_of_mass_mm": center,
                "is_valid": True,
            }
        )
    volume = sum(record["volume_mm3"] for record in records)
    center = [
        sum(
            record["center_of_mass_mm"][axis] * record["volume_mm3"]
            for record in records
        )
        / volume
        for axis in range(3)
    ]
    bbox = shape.BoundingBox()
    return {
        "volume_mm3": volume,
        "bbox_mm": {
            "min": [bbox.xmin, bbox.ymin, bbox.zmin],
            "max": [bbox.xmax, bbox.ymax, bbox.zmax],
        },
        "obb_mm": measure_oriented_bounding_box(shape),
        "center_of_mass_mm": center,
        "solid_count": len(records),
        "solids": records,
        "solid_policy": "all_relevant_solids",
    }


def _measurements_match(before: dict, after: dict) -> bool:
    if before["solid_count"] != after["solid_count"]:
        return False
    scalar_pairs = [(before["volume_mm3"], after["volume_mm3"])]
    scalar_pairs.extend(
        (left["volume_mm3"], right["volume_mm3"])
        for left, right in zip(before["solids"], after["solids"], strict=True)
    )
    vector_pairs = [
        (before["bbox_mm"]["min"], after["bbox_mm"]["min"]),
        (before["bbox_mm"]["max"], after["bbox_mm"]["max"]),
        (before["center_of_mass_mm"], after["center_of_mass_mm"]),
        (before["obb_mm"]["size_mm"], after["obb_mm"]["size_mm"]),
    ]
    for left, right in zip(before["solids"], after["solids"], strict=True):
        vector_pairs.extend(
            [
                (left["bbox_mm"]["min"], right["bbox_mm"]["min"]),
                (left["bbox_mm"]["max"], right["bbox_mm"]["max"]),
                (left["center_of_mass_mm"], right["center_of_mass_mm"]),
            ]
        )
    return all(
        math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-7)
        for left, right in scalar_pairs
    ) and all(
        math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-7)
        for left_vector, right_vector in vector_pairs
        for left, right in zip(left_vector, right_vector, strict=True)
    )


def _export_and_reimport_posed(payload: dict, posed, posed_measurements: dict):
    import cadquery as cq

    raw_path = payload["posed_export_path"]
    if raw_path is None:
        return posed_measurements, None
    export_path = Path(raw_path)
    if not export_path.is_absolute() or export_path.suffix.lower() != ".step":
        raise ValueError("posed reference export must be an absolute .step path")
    if export_path.exists() or export_path.is_symlink():
        raise ValueError("posed reference export path must not pre-exist")
    parent = export_path.parent
    if parent.is_symlink() or not parent.resolve(strict=True).is_dir():
        raise ValueError("posed reference export parent must be a real directory")
    if parent.resolve(strict=True) / export_path.name != export_path:
        raise ValueError("posed reference export path must not traverse or alias")

    staged_export = Path(payload["source_path"]).parent / "posed-reference-export.step"
    if staged_export.exists() or staged_export.is_symlink():
        raise ValueError("private posed reference staging path must not pre-exist")
    cq.exporters.export(posed, str(staged_export))
    staged_sha256, staged_size = _hash_file(staged_export)
    if staged_size <= 0:
        raise ValueError("private posed reference export is empty")
    # Copy the fixed driver's private export into the caller-owned run path
    # with O_EXCL semantics.  A racing pre-existing file or symlink is never
    # overwritten, and only these exact serialized bytes can be re-imported.
    with staged_export.open("rb") as source, export_path.open("xb") as destination:
        while chunk := source.read(1024 * 1024):
            destination.write(chunk)
        destination.flush()
        os.fsync(destination.fileno())
    if export_path.is_symlink() or not export_path.resolve(strict=True).is_file():
        raise ValueError("posed reference export is not a regular STEP file")
    first_sha256, first_size = _hash_file(export_path)
    if first_sha256 != staged_sha256 or first_size != staged_size:
        raise ValueError("posed reference export does not match fixed driver bytes")

    reimported = cq.importers.importStep(str(export_path)).solids().vals()
    if not reimported:
        raise ValueError("posed reference export must re-import solid bodies")
    reimported_shape = (
        reimported[0]
        if len(reimported) == 1
        else cq.Compound.makeCompound(reimported)
    )
    reimported_measurements = _solid_measurements(
        reimported_shape,
        source_sha256=payload["source_sha256"],
        body_id=payload["body_id"],
    )
    if not _measurements_match(posed_measurements, reimported_measurements):
        raise ValueError("posed reference export changed geometry during serialization")
    final_sha256, final_size = _hash_file(export_path)
    if final_sha256 != first_sha256 or final_size != first_size:
        raise ValueError("posed reference export changed during re-import verification")

    provenance = {
        "path": str(export_path),
        "sha256": final_sha256,
        "size_bytes": final_size,
        "source_sha256": payload["source_sha256"],
        "source_size_bytes": payload["source_size_bytes"],
        "target_frame_id": payload["target_frame_id"],
        "pose": payload["pose"],
        "length_unit": "mm",
        "coordinate_convention": "right-handed-z-up",
        "solid_count": reimported_measurements["solid_count"],
        "is_valid": True,
        "reimport_verified": True,
        **reimported_measurements,
    }
    return reimported_measurements, provenance


def _measure(payload: dict) -> dict:
    import cadquery as cq
    from cad_runner.step_measurements import measure_step_file

    source_path = Path(payload["source_path"])
    if source_path.is_symlink() or not source_path.resolve(strict=True).is_file():
        raise ValueError("staged reference STEP must be a regular file")
    source_sha256, source_size = _hash_file(source_path)
    if (
        source_sha256 != payload["source_sha256"]
        or source_size != payload["source_size_bytes"]
    ):
        raise ValueError("staged reference STEP does not match its hash provenance")
    imported = cq.importers.importStep(str(source_path))
    solids = imported.solids().vals()
    if not solids:
        raise ValueError("approved reference STEP must contain solid bodies")
    local = solids[0] if len(solids) == 1 else cq.Compound.makeCompound(solids)
    _solid_measurements(
        local,
        source_sha256=payload["source_sha256"],
        body_id=payload["body_id"],
    )

    location = _location_from_pose(payload["pose"])
    posed_solids = [solid.moved(location) for solid in solids]
    posed = (
        posed_solids[0]
        if len(posed_solids) == 1
        else cq.Compound.makeCompound(posed_solids)
    )
    posed_measurements = _solid_measurements(
        posed,
        source_sha256=payload["source_sha256"],
        body_id=payload["body_id"],
    )
    measurements, posed_export = _export_and_reimport_posed(
        payload, posed, posed_measurements
    )
    measured_geometry = None
    if payload["hole_probes"]:
        assert posed_export is not None
        measured_geometry = measure_step_file(
            posed_export["path"],
            expected_sha256=posed_export["sha256"],
            hole_probes=payload["hole_probes"],
        )
        if measured_geometry.get("status") != "ok":
            raise ValueError(
                "posed reference STEP measurement failed: "
                f"{measured_geometry.get('error', 'unknown measurement error')}"
            )
    final_sha256, final_size = _hash_file(source_path)
    if final_sha256 != source_sha256 or final_size != source_size:
        raise ValueError("staged reference STEP changed during measurement")

    facts = {
        "kind": "reference_step_geometry",
        "artifact_id": payload["artifact_id"],
        "body_id": payload["body_id"],
        "source_sha256": payload["source_sha256"],
        "source_size_bytes": payload["source_size_bytes"],
        "source_datum_id": payload["source_datum_id"],
        "target_frame_id": payload["target_frame_id"],
        "transform_id": payload["transform_id"],
        "pose": payload["pose"],
        "posed_export": posed_export,
        "length_unit": "mm",
        "coordinate_convention": "right-handed-z-up",
        "solid_count": measurements["solid_count"],
        "is_valid": True,
        **measurements,
    }
    if measured_geometry is not None:
        facts["measured_geometry"] = measured_geometry
    return facts


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m cad_runner.reference_geometry CONFIG.json")
    try:
        payload = _load_config(Path(sys.argv[1]))
        facts = _measure(payload)
        print(json.dumps({"status": "ok", "facts": facts}, allow_nan=False))
    except Exception as exc:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "traceback": traceback.format_exc()[-3000:],
                }
            )
        )


if __name__ == "__main__":
    main()
