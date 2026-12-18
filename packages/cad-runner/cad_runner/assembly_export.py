"""Deterministic, all-solid STEP assembly export with hash-bound evidence."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any

from .runner import CadResult, DEFAULT_TIMEOUT_S

ASSEMBLY_EXPORT_SCHEMA_VERSION = "assembly-export-evidence/v2"
IDENTITY_POSE = {
    "translation_mm": [0.0, 0.0, 0.0],
    "rotation_quat": [1.0, 0.0, 0.0, 0.0],
}
_PART_KEYS = {"id", "pose", "source_sha256", "source_size_bytes", "step"}
_POSE_KEYS = {"rotation_quat", "translation_mm"}
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_MAX_ABS_COORDINATE_MM = 1_000_000.0
_MAX_FACE_COUNT = 100_000


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _finite_vector(value: object, *, length: int, field: str) -> list[float]:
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
        raise ValueError(f"{field} must contain exactly {length} finite numbers")
    result = [float(item) for item in value]
    if any(abs(item) > _MAX_ABS_COORDINATE_MM for item in result):
        raise ValueError(f"{field} exceeds the coordinate bound")
    return result


def _validated_pose(value: object) -> dict[str, list[float]]:
    if not isinstance(value, dict) or set(value) != _POSE_KEYS:
        raise ValueError("assembly pose has an invalid exact protocol shape")
    translation = _finite_vector(
        value["translation_mm"], length=3, field="translation_mm"
    )
    quaternion = _finite_vector(
        value["rotation_quat"], length=4, field="rotation_quat"
    )
    norm = math.sqrt(sum(item * item for item in quaternion))
    if abs(norm - 1.0) > 1e-6:
        raise ValueError("rotation_quat must be a unit quaternion")
    return {"translation_mm": translation, "rotation_quat": quaternion}


def _location_from_pose(pose: dict[str, list[float]]):
    """Quaternion [w,x,y,z] plus translation in mm to ``cq.Location``."""

    import cadquery as cq

    translation = pose["translation_mm"]
    w, x, y, z = pose["rotation_quat"]
    w = max(-1.0, min(1.0, w))
    angle_deg = math.degrees(2.0 * math.acos(w))
    scale = math.sqrt(max(0.0, 1.0 - w * w))
    axis = (1.0, 0.0, 0.0) if scale < 1e-9 else (x / scale, y / scale, z / scale)
    return cq.Location(cq.Vector(*translation), cq.Vector(*axis), angle_deg)


def _shape_transform_matrix(shape) -> list[list[float]]:
    transform = shape.wrapped.Location().Transformation()
    matrix = [
        [float(transform.Value(row, column)) for column in range(1, 5)]
        for row in range(1, 4)
    ]
    if any(not math.isfinite(value) for row in matrix for value in row):
        raise ValueError("assembly solid transform is not finite")
    return matrix


def _aggregate_measurements(shape) -> dict[str, Any]:
    from cad_runner.step_measurements import measure_oriented_bounding_box

    bbox = shape.BoundingBox()
    volume = float(shape.Volume())
    bounds = [bbox.xmin, bbox.ymin, bbox.zmin, bbox.xmax, bbox.ymax, bbox.zmax]
    if (
        not math.isfinite(volume)
        or volume <= 0.0
        or any(
            not math.isfinite(value) or abs(value) > _MAX_ABS_COORDINATE_MM
            for value in bounds
        )
    ):
        raise ValueError("assembly aggregate measurement is invalid or out of bounds")
    return {
        "volume_mm3": volume,
        "bbox_mm": {
            "min": [bbox.xmin, bbox.ymin, bbox.zmin],
            "max": [bbox.xmax, bbox.ymax, bbox.zmax],
        },
        "obb_mm": measure_oriented_bounding_box(shape),
    }


def _measurements_match(before: dict[str, Any], after: dict[str, Any]) -> bool:
    scalar_pairs = [(before["volume_mm3"], after["volume_mm3"])]
    vector_pairs = [
        (before["bbox_mm"]["min"], after["bbox_mm"]["min"]),
        (before["bbox_mm"]["max"], after["bbox_mm"]["max"]),
        (
            sorted(before["obb_mm"]["size_mm"]),
            sorted(after["obb_mm"]["size_mm"]),
        ),
    ]
    return all(
        math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-7)
        for left, right in scalar_pairs
    ) and all(
        math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-7)
        for left_vector, right_vector in vector_pairs
        for left, right in zip(left_vector, right_vector, strict=True)
    )


def _load_part(part: dict[str, Any]):
    import cadquery as cq

    from cad_runner.step_measurements import select_solid_set

    source_path = Path(part["step"])
    if source_path.is_symlink() or not source_path.resolve(strict=True).is_file():
        raise ValueError("assembly source STEP must be a regular file")
    source_sha256, source_size = _hash_file(source_path)
    if (
        source_sha256 != part["source_sha256"]
        or source_size != part["source_size_bytes"]
    ):
        raise ValueError("assembly source STEP does not match its hash provenance")
    imported = cq.importers.importStep(str(source_path))
    selections = select_solid_set(imported)
    location = _location_from_pose(part["pose"])
    records: list[dict[str, Any]] = []
    posed_solids = []
    first_by_fingerprint: dict[str, dict[str, Any]] = {}
    total_faces = 0
    for ordinal, selection in enumerate(selections):
        local = selection.solid
        total_faces += len(local.Faces())
        if total_faces > _MAX_FACE_COUNT:
            raise ValueError(f"assembly part {part['id']} exceeds the face-count limit")
        volume = float(local.Volume())
        if not math.isfinite(volume) or volume <= 0.0:
            raise ValueError(f"assembly part {part['id']} has invalid solid volume")
        posed = local.moved(location)
        if not posed.isValid():
            raise ValueError(f"assembly part {part['id']} has an invalid posed solid")
        posed_solids.append(posed)
        topology_path = "/".join(str(value) for value in selection.topology_path)
        identity_seed = (
            f"{source_sha256}:{part['id']}:{topology_path}:{ordinal}"
        )
        local_bbox = local.BoundingBox()
        posed_bbox = posed.BoundingBox()
        fingerprint_payload = (
            round(volume, 9),
            tuple(
                sorted(
                    round(value, 9)
                    for value in (local_bbox.xlen, local_bbox.ylen, local_bbox.zlen)
                )
            ),
            len(local.Faces()),
        )
        fingerprint = hashlib.sha256(repr(fingerprint_payload).encode()).hexdigest()
        record = {
            "solid_id": (
                f"solid-{hashlib.sha256(identity_seed.encode()).hexdigest()[:20]}"
            ),
            "topology_path": f"root/{topology_path}",
            "topology_ordinal": ordinal,
            "geometry_fingerprint": fingerprint,
            "source_transform_matrix_3x4": _shape_transform_matrix(local),
            "posed_transform_matrix_3x4": _shape_transform_matrix(posed),
            "volume_mm3": volume,
            "posed_bbox_mm": {
                "min": [posed_bbox.xmin, posed_bbox.ymin, posed_bbox.zmin],
                "max": [posed_bbox.xmax, posed_bbox.ymax, posed_bbox.zmax],
            },
            "duplicate_geometry_of": None,
            "coincident_duplicate": False,
            "is_valid": True,
        }
        first = first_by_fingerprint.get(fingerprint)
        if first is None:
            first_by_fingerprint[fingerprint] = record
        else:
            record["duplicate_geometry_of"] = first["solid_id"]
            record["coincident_duplicate"] = all(
                math.isclose(left, right, rel_tol=0.0, abs_tol=1e-7)
                for key in ("min", "max")
                for left, right in zip(
                    record["posed_bbox_mm"][key],
                    first["posed_bbox_mm"][key],
                    strict=True,
                )
            )
        records.append(record)
    final_sha256, final_size = _hash_file(source_path)
    if final_sha256 != source_sha256 or final_size != source_size:
        raise ValueError(f"assembly source STEP {part['id']} changed during import")
    return posed_solids, {
        "part_id": part["id"],
        "source_sha256": source_sha256,
        "source_size_bytes": source_size,
        "pose": part["pose"],
        "solid_count": len(records),
        "solid_policy": "all_relevant_solids",
        "solids": records,
    }


def _load_config(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise ValueError("assembly config must not be a symlink")
    payload = json.loads(path.resolve(strict=True).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or set(payload) != {"out", "parts"}:
        raise ValueError("assembly config has an invalid exact protocol shape")
    parts = payload["parts"]
    if not isinstance(parts, list) or not parts:
        raise ValueError("assembly export requires at least one part")
    seen: set[str] = set()
    for part in parts:
        if not isinstance(part, dict) or set(part) != _PART_KEYS:
            raise ValueError("assembly part has an invalid exact protocol shape")
        part_id = part["id"]
        if not isinstance(part_id, str) or not _SAFE_ID.fullmatch(part_id):
            raise ValueError("assembly part id is invalid")
        if part_id in seen:
            raise ValueError("assembly part ids must be unique")
        seen.add(part_id)
        if (
            not isinstance(part["source_sha256"], str)
            or len(part["source_sha256"]) != 64
            or any(char not in "0123456789abcdef" for char in part["source_sha256"])
            or isinstance(part["source_size_bytes"], bool)
            or not isinstance(part["source_size_bytes"], int)
            or part["source_size_bytes"] <= 0
        ):
            raise ValueError("assembly part hash provenance is invalid")
        _validated_pose(part["pose"])
    out_path = Path(payload["out"])
    if not out_path.is_absolute() or out_path.suffix.casefold() not in {".step", ".stp"}:
        raise ValueError("assembly output must be an absolute STEP path")
    if out_path.exists() or out_path.is_symlink():
        raise ValueError("assembly output must not pre-exist")
    parent = out_path.parent
    if parent.is_symlink() or not parent.resolve(strict=True).is_dir():
        raise ValueError("assembly output parent must be a real directory")
    if parent.resolve(strict=True) / out_path.name != out_path:
        raise ValueError("assembly output path must not traverse or alias")
    return payload


def _export(payload: dict[str, Any]) -> dict[str, Any]:
    import cadquery as cq

    part_records = []
    all_posed_solids = []
    assembly = cq.Assembly()
    for part in payload["parts"]:
        posed_solids, record = _load_part(part)
        part_records.append(record)
        all_posed_solids.extend(posed_solids)
        shape = (
            posed_solids[0]
            if len(posed_solids) == 1
            else cq.Compound.makeCompound(posed_solids)
        )
        assembly.add(shape, name=part["id"])
    aggregate = (
        all_posed_solids[0]
        if len(all_posed_solids) == 1
        else cq.Compound.makeCompound(all_posed_solids)
    )
    before = _aggregate_measurements(aggregate)

    output_path = Path(payload["out"])
    staged_path = output_path.parent / f".{output_path.name}.staged-{os.getpid()}"
    if staged_path.exists() or staged_path.is_symlink():
        raise ValueError("assembly staging path unexpectedly exists")
    try:
        assembly.save(str(staged_path), "STEP")
        staged_sha256, staged_size = _hash_file(staged_path)
        if staged_size <= 0:
            raise ValueError("assembly STEP export is empty")
        os.link(staged_path, output_path)
    finally:
        staged_path.unlink(missing_ok=True)
    try:
        output_sha256, output_size = _hash_file(output_path)
        if output_sha256 != staged_sha256 or output_size != staged_size:
            raise ValueError("assembly output bytes changed during publication")
        reimported_solids = cq.importers.importStep(str(output_path)).solids().vals()
        if len(reimported_solids) != len(all_posed_solids):
            raise ValueError("assembly STEP re-import changed the solid count")
        if any(not solid.isValid() for solid in reimported_solids):
            raise ValueError("assembly STEP re-import contains an invalid solid")
        reimported = (
            reimported_solids[0]
            if len(reimported_solids) == 1
            else cq.Compound.makeCompound(reimported_solids)
        )
        after = _aggregate_measurements(reimported)
        if not _measurements_match(before, after):
            raise ValueError("assembly STEP serialization changed measured geometry")
        final_sha256, final_size = _hash_file(output_path)
        if final_sha256 != output_sha256 or final_size != output_size:
            raise ValueError("assembly output changed during re-import verification")
    except Exception:
        output_path.unlink(missing_ok=True)
        raise
    return {
        "schema_version": ASSEMBLY_EXPORT_SCHEMA_VERSION,
        "kind": "assembly_step_export",
        "path": str(output_path),
        "sha256": final_sha256,
        "size_bytes": final_size,
        "length_unit": "mm",
        "coordinate_convention": "right-handed-z-up",
        "part_count": len(part_records),
        "solid_count": len(all_posed_solids),
        "solid_policy": "all_relevant_solids",
        "parts": part_records,
        "reimport_verified": True,
        **after,
    }


def _canonical_parts(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(parts, list) or not parts:
        raise ValueError("assembly export requires a non-empty parts list")
    canonical = []
    seen: set[str] = set()
    for index, raw in enumerate(parts):
        if not isinstance(raw, dict) or not {"id", "step"}.issubset(raw):
            raise ValueError(f"parts[{index}] must name id and step")
        if set(raw) - {"id", "step", "pose"}:
            raise ValueError(f"parts[{index}] has unexpected fields")
        part_id = raw["id"]
        if not isinstance(part_id, str) or not _SAFE_ID.fullmatch(part_id):
            raise ValueError(f"parts[{index}].id is invalid")
        if part_id in seen:
            raise ValueError("assembly part ids must be unique")
        seen.add(part_id)
        source_path = Path(raw["step"])
        if source_path.is_symlink() or not source_path.resolve(strict=True).is_file():
            raise ValueError(f"parts[{index}].step must be a regular file")
        if source_path.suffix.casefold() not in {".step", ".stp"}:
            raise ValueError(f"parts[{index}].step must have a STEP suffix")
        sha256, size = _hash_file(source_path)
        if size <= 0:
            raise ValueError(f"parts[{index}].step must not be empty")
        canonical.append(
            {
                "id": part_id,
                "step": str(source_path.resolve(strict=True)),
                "pose": _validated_pose(raw.get("pose", IDENTITY_POSE)),
                "source_sha256": sha256,
                "source_size_bytes": size,
            }
        )
    return canonical


def _verify_parent_result(
    result: CadResult,
    *,
    child_output_path: Path,
    output_path: Path,
    canonical_parts: list[dict[str, Any]],
) -> CadResult:
    if not result.ok:
        return result
    facts = result.facts
    expected_keys = {
        "bbox_mm",
        "coordinate_convention",
        "kind",
        "length_unit",
        "obb_mm",
        "part_count",
        "parts",
        "path",
        "reimport_verified",
        "schema_version",
        "sha256",
        "size_bytes",
        "solid_count",
        "solid_policy",
        "volume_mm3",
    }
    try:
        actual_sha256, actual_size = _hash_file(child_output_path)
    except OSError:
        return CadResult(
            status="protocol_error",
            error_type="InvalidAssemblyExport",
            error="assembly output is missing or unreadable",
        )
    valid_parts = (
        isinstance(facts.get("parts"), list)
        and len(facts["parts"]) == len(canonical_parts)
        and all(
            isinstance(record, dict)
            and record.get("part_id") == expected["id"]
            and record.get("source_sha256") == expected["source_sha256"]
            and record.get("source_size_bytes") == expected["source_size_bytes"]
            and record.get("pose") == expected["pose"]
            and record.get("solid_policy") == "all_relevant_solids"
            and isinstance(record.get("solid_count"), int)
            and not isinstance(record.get("solid_count"), bool)
            and record["solid_count"] >= 1
            and isinstance(record.get("solids"), list)
            and len(record["solids"]) == record["solid_count"]
            for record, expected in zip(
                facts.get("parts", []), canonical_parts, strict=True
            )
        )
    )
    if (
        set(facts) != expected_keys
        or facts.get("schema_version") != ASSEMBLY_EXPORT_SCHEMA_VERSION
        or facts.get("kind") != "assembly_step_export"
        or facts.get("path") != str(child_output_path)
        or facts.get("sha256") != actual_sha256
        or facts.get("size_bytes") != actual_size
        or facts.get("length_unit") != "mm"
        or facts.get("coordinate_convention") != "right-handed-z-up"
        or facts.get("solid_policy") != "all_relevant_solids"
        or facts.get("part_count") != len(canonical_parts)
        or facts.get("reimport_verified") is not True
        or not valid_parts
    ):
        return CadResult(
            status="protocol_error",
            error_type="InvalidAssemblyExport",
            error="assembly export facts do not match the exact hash-bound request",
        )
    try:
        os.link(child_output_path, output_path)
        published_sha256, published_size = _hash_file(output_path)
        if published_sha256 != actual_sha256 or published_size != actual_size:
            raise OSError("published assembly bytes do not match verified child bytes")
    except OSError as exc:
        try:
            same_inode = (
                output_path.exists()
                and child_output_path.exists()
                and output_path.stat().st_dev == child_output_path.stat().st_dev
                and output_path.stat().st_ino == child_output_path.stat().st_ino
            )
        except OSError:
            same_inode = False
        if same_inode:
            output_path.unlink(missing_ok=True)
        return CadResult(
            status="protocol_error",
            error_type="AssemblyPublicationError",
            error=f"could not publish verified assembly without overwrite: {exc}",
        )
    retained_facts = dict(facts)
    retained_facts["path"] = str(output_path)
    return CadResult(status="ok", facts=retained_facts)


def run_assembly_export(
    parts: list[dict[str, Any]],
    out: str | Path,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> CadResult:
    """Export every solid from every exact input and return verified evidence."""

    try:
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s <= 0:
            raise ValueError("timeout_s must be a positive integer")
        canonical_parts = _canonical_parts(parts)
        output_path = Path(out).absolute()
        if output_path.suffix.casefold() not in {".step", ".stp"}:
            raise ValueError("assembly output must have a STEP suffix")
        if output_path.exists() or output_path.is_symlink():
            raise ValueError("assembly output must not pre-exist")
        if output_path.parent.is_symlink() or not output_path.parent.resolve(
            strict=True
        ).is_dir():
            raise ValueError("assembly output parent must be a real directory")
        with tempfile.TemporaryDirectory(
            prefix=".lattice-assembly-export-", dir=output_path.parent
        ) as private_output:
            child_output_path = Path(private_output) / "assembly.step"
            config = {"parts": canonical_parts, "out": str(child_output_path)}
            with tempfile.NamedTemporaryFile(
                "w", suffix=".json", encoding="utf-8", delete=False
            ) as file:
                json.dump(config, file, allow_nan=False, sort_keys=True)
                config_path = Path(file.name)
            try:
                process = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "cad_runner.assembly_export",
                        str(config_path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return CadResult(status="timeout", error=f"exceeded {timeout_s}s")
            finally:
                config_path.unlink(missing_ok=True)
            stdout = process.stdout.strip()
            if process.returncode != 0 or not stdout:
                return CadResult(
                    status=(
                        "protocol_error" if process.returncode == 0 else "exec_error"
                    ),
                    error_type="EmptyOutput" if not stdout else "ProcessExit",
                    error=(stdout or process.stderr)[-2000:],
                )
            try:
                payload = json.loads(stdout.splitlines()[-1])
            except json.JSONDecodeError:
                return CadResult(
                    status="protocol_error", error_type="BadJSON", error=stdout[-2000:]
                )
            if not isinstance(payload, dict) or payload.get("status") not in {
                "ok",
                "error",
            }:
                return CadResult(
                    status="protocol_error",
                    error_type="InvalidPayload",
                    error="assembly exporter returned an invalid protocol payload",
                )
            if payload["status"] != "ok":
                return CadResult(
                    status="exec_error",
                    error_type=payload.get("error_type"),
                    error=payload.get("error"),
                    traceback=payload.get("traceback"),
                )
            return _verify_parent_result(
                CadResult(status="ok", facts=payload.get("facts", {})),
                child_output_path=child_output_path,
                output_path=output_path,
                canonical_parts=canonical_parts,
            )
    except (OSError, TypeError, ValueError) as exc:
        return CadResult(
            status="policy_error",
            error_type=type(exc).__name__,
            error=str(exc),
        )


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m cad_runner.assembly_export CONFIG.json")
    try:
        payload = _load_config(Path(sys.argv[1]))
        print(
            json.dumps(
                {"status": "ok", "facts": _export(payload)},
                allow_nan=False,
                sort_keys=True,
            )
        )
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
