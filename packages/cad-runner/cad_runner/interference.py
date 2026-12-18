"""Contained exact-body assembly interference measurement.

The parent freezes every STEP body and supplies immutable hash provenance plus
one explicit source-to-assembly pose.  This fixed driver imports each body once,
applies that pose once, and reports exact body/component ownership in mm using a
right-handed Z-up convention.
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
import traceback
from pathlib import Path


_CONFIG_KEYS = {"bodies", "coordinate_convention", "length_unit", "pairs"}
_BODY_KEYS = {
    "body_id",
    "component_id",
    "pose",
    "source_frame_id",
    "source_path",
    "source_sha256",
    "source_size_bytes",
    "target_frame_id",
}
_PAIR_KEYS = {"body_id_a", "body_id_b"}
_POSE_KEYS = {"rotation_quat_wxyz", "translation_mm"}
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
        not isinstance(value, list)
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


def _location_from_pose(pose: object):
    """Convert an explicit source-to-target quaternion/translation to Location."""

    import cadquery as cq

    if not isinstance(pose, dict) or set(pose) != _POSE_KEYS:
        raise ValueError("interference pose has an invalid exact protocol shape")
    translation = _finite_vector(
        pose["translation_mm"], length=3, field="translation_mm"
    )
    quaternion = _finite_vector(
        pose["rotation_quat_wxyz"], length=4, field="rotation_quat_wxyz"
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
        raise ValueError("interference config must not be a symlink")
    payload = json.loads(path.resolve(strict=True).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or set(payload) != _CONFIG_KEYS:
        raise ValueError("interference config has an invalid exact protocol shape")
    if payload["length_unit"] != "mm":
        raise ValueError("interference length_unit must be 'mm'")
    if payload["coordinate_convention"] != "right-handed-z-up":
        raise ValueError(
            "interference coordinate_convention must be 'right-handed-z-up'"
        )
    bodies = payload["bodies"]
    pairs = payload["pairs"]
    if not isinstance(bodies, list) or len(bodies) < 2:
        raise ValueError("interference config requires at least two exact bodies")
    if not isinstance(pairs, list) or not pairs:
        raise ValueError("interference config requires at least one exact body pair")

    body_ids: set[str] = set()
    component_ids: set[str] = set()
    target_frames: set[str] = set()
    for body in bodies:
        if not isinstance(body, dict) or set(body) != _BODY_KEYS:
            raise ValueError("interference body has an invalid exact protocol shape")
        for field in (
            "body_id",
            "component_id",
            "source_frame_id",
            "source_path",
            "source_sha256",
            "target_frame_id",
        ):
            if not isinstance(body[field], str) or not body[field]:
                raise ValueError(f"interference body field {field} must be non-empty")
        if body["body_id"] in body_ids or body["component_id"] in component_ids:
            raise ValueError("interference bodies must have unique body and component IDs")
        body_ids.add(body["body_id"])
        component_ids.add(body["component_id"])
        target_frames.add(body["target_frame_id"])
        if (
            len(body["source_sha256"]) != 64
            or any(character not in "0123456789abcdef" for character in body["source_sha256"])
        ):
            raise ValueError("interference source_sha256 must be lowercase hexadecimal")
        if (
            isinstance(body["source_size_bytes"], bool)
            or not isinstance(body["source_size_bytes"], int)
            or body["source_size_bytes"] <= 0
        ):
            raise ValueError("interference source_size_bytes must be positive")
        _location_from_pose(body["pose"])
    if len(target_frames) != 1:
        raise ValueError("all interference bodies must be posed into one exact target frame")

    seen_pairs: set[frozenset[str]] = set()
    for pair in pairs:
        if not isinstance(pair, dict) or set(pair) != _PAIR_KEYS:
            raise ValueError("interference pair has an invalid exact protocol shape")
        pair_ids = (pair["body_id_a"], pair["body_id_b"])
        if any(not isinstance(body_id, str) or body_id not in body_ids for body_id in pair_ids):
            raise ValueError("interference pair references an unknown exact body")
        unordered = frozenset(pair_ids)
        if len(unordered) != 2 or unordered in seen_pairs:
            raise ValueError("interference pair repeats or self-pairs an exact body")
        seen_pairs.add(unordered)
    return payload


def _load_posed(body: dict):
    import cadquery as cq

    from cad_runner.step_measurements import select_solid_set

    source_path = Path(body["source_path"])
    if source_path.is_symlink() or not source_path.resolve(strict=True).is_file():
        raise ValueError("staged interference STEP must be a regular file")
    source_sha256, source_size = _hash_file(source_path)
    if (
        source_sha256 != body["source_sha256"]
        or source_size != body["source_size_bytes"]
    ):
        raise ValueError("staged interference STEP does not match its hash provenance")

    imported = cq.importers.importStep(str(source_path))
    selections = select_solid_set(imported)
    location = _location_from_pose(body["pose"])
    records: list[dict] = []
    posed_solids = []
    total_faces = 0
    first_by_fingerprint: dict[str, dict] = {}
    for ordinal, selection in enumerate(selections):
        local = selection.solid
        total_faces += len(local.Faces())
        if total_faces > _MAX_FACE_COUNT:
            raise ValueError(
                f"interference body {body['body_id']} exceeds the face-count limit"
            )
        local_volume = float(local.Volume())
        if not math.isfinite(local_volume) or local_volume <= 0.0:
            raise ValueError(f"interference body {body['body_id']} has invalid volume")
        posed = local.moved(location)
        if not posed.isValid():
            raise ValueError(f"posed interference body {body['body_id']} is invalid")
        posed_solids.append(posed)
        topology_path = "/".join(str(value) for value in selection.topology_path)
        identity_seed = (
            f"{body['source_sha256']}:{body['body_id']}:{topology_path}:{ordinal}"
        )
        local_bbox = local.BoundingBox()
        posed_bbox = posed.BoundingBox()
        fingerprint_payload = (
            round(local_volume, 9),
            tuple(
                sorted(
                    round(value, 9)
                    for value in (
                        local_bbox.xlen,
                        local_bbox.ylen,
                        local_bbox.zlen,
                    )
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
            "volume_mm3": local_volume,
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

    posed_shape = (
        posed_solids[0]
        if len(posed_solids) == 1
        else cq.Compound.makeCompound(posed_solids)
    )
    final_sha256, final_size = _hash_file(source_path)
    if final_sha256 != source_sha256 or final_size != source_size:
        raise ValueError(f"interference body {body['body_id']} changed during import")
    return posed_shape, posed_solids, {
        "body_id": body["body_id"],
        "component_id": body["component_id"],
        "source_sha256": body["source_sha256"],
        "source_size_bytes": body["source_size_bytes"],
        "source_frame_id": body["source_frame_id"],
        "target_frame_id": body["target_frame_id"],
        "pose": body["pose"],
        "solid_count": len(records),
        "solid_policy": "all_relevant_solids",
        "solids": records,
    }


def _shape_transform_matrix(shape) -> list[list[float]]:
    transform = shape.wrapped.Location().Transformation()
    matrix = [
        [float(transform.Value(row, column)) for column in range(1, 5)]
        for row in range(1, 4)
    ]
    if any(not math.isfinite(value) for row in matrix for value in row):
        raise ValueError("interference solid transform is not finite")
    return matrix


def _union_common_volume(solids_a: list, solids_b: list) -> float:
    """Measure the union of every pairwise common to avoid duplicate counting."""

    common_shapes = []
    for solid_a in solids_a:
        for solid_b in solids_b:
            common = solid_a.intersect(solid_b)
            volume = float(common.Volume()) if common else 0.0
            if not math.isfinite(volume) or volume < 0.0:
                raise ValueError("interference boolean returned an invalid common volume")
            if volume > 1e-12:
                common_shapes.append(common)
    if not common_shapes:
        return 0.0
    united = common_shapes[0]
    for common in common_shapes[1:]:
        united = united.fuse(common)
    common_volume = float(united.Volume())
    if not math.isfinite(common_volume) or common_volume < 0.0:
        raise ValueError("interference union returned an invalid common volume")
    return common_volume


def _minimum_distance(solids_a: list, solids_b: list) -> float | None:
    """Closest approach between two posed solid sets, or None if it cannot be had.

    None means "not measured", never "touching". A caller must not read an absent
    gap as zero: zero is a real and legal assembled condition (two parts in
    contact), so conflating the two would invent evidence.

    Every failure path returns None rather than raising. This runs beside the
    interference volume, and that volume is what decides the assembly verdict; an
    added measurement must never be able to take the deciding one down with it.
    """

    try:
        from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    except Exception:  # noqa: BLE001 - no solver, no gap, no failure
        return None
    best: float | None = None
    for left in solids_a:
        for right in solids_b:
            try:
                solver = BRepExtrema_DistShapeShape(left.wrapped, right.wrapped)
                if not solver.IsDone():
                    continue
                value = float(solver.Value())
            except Exception:  # noqa: BLE001 - one unmeasurable pair is not fatal
                continue
            if not math.isfinite(value) or value < 0.0:
                continue
            best = value if best is None else min(best, value)
    return best


def _measure(payload: dict) -> dict:
    bodies = {body["body_id"]: body for body in payload["bodies"]}
    loaded = {body_id: _load_posed(body) for body_id, body in bodies.items()}
    records = []
    for pair in payload["pairs"]:
        body_a = bodies[pair["body_id_a"]]
        body_b = bodies[pair["body_id_b"]]
        evidence_a = loaded[body_a["body_id"]][2]
        evidence_b = loaded[body_b["body_id"]][2]
        common_volume = _union_common_volume(
            loaded[body_a["body_id"]][1], loaded[body_b["body_id"]][1]
        )
        # THE GAP, NOT ONLY THE OVERLAP.
        #
        # Interference answers "do these occupy the same space". It is structurally
        # blind to a fit that is too LOOSE: a 35 mm bore on a 30 mm shaft shares no
        # volume at all, so an overlap-only check reports it correct. Measured on a
        # real gearbox run, four gear bores were invented independently of the shafts
        # they mount on and nothing in this measurement could see it.
        #
        # Computed AFTER the volume and in its own try, deliberately.
        # `BRepExtrema_DistShapeShape` is O(n^2) over faces and can throw or exhaust
        # the runner budget. If a distance failure could abort this loop it would
        # suppress `common_volume_mm3` and silently un-fire the interference verdict
        # that only just started working -- a weakening dressed up as an addition.
        # An uncomputable gap is recorded ABSENT, never 0.0: zero reads as touching,
        # which is a legitimate assembled condition.
        if common_volume > 0.0:
            # Positive shared volume means the surfaces intersect, so closest
            # approach is exactly zero; avoid the expensive distance solver.
            minimum_distance = 0.0
        else:
            try:
                minimum_distance = _minimum_distance(
                    loaded[body_a["body_id"]][1], loaded[body_b["body_id"]][1]
                )
            except Exception:  # noqa: BLE001 - gap failure cannot suppress volume
                minimum_distance = None
        records.append(
            {
                "minimum_distance_mm": minimum_distance,
                "pair": [body_a["component_id"], body_b["component_id"]],
                "body_pair": [body_a["body_id"], body_b["body_id"]],
                "source_sha256_pair": [
                    body_a["source_sha256"],
                    body_b["source_sha256"],
                ],
                "length_unit": "mm",
                "coordinate_convention": "right-handed-z-up",
                "solid_policy": "all_relevant_solids",
                "solid_count_pair": [
                    evidence_a["solid_count"],
                    evidence_b["solid_count"],
                ],
                "solid_ids_pair": [
                    [solid["solid_id"] for solid in evidence_a["solids"]],
                    [solid["solid_id"] for solid in evidence_b["solids"]],
                ],
                "common_volume_mm3": common_volume,
            }
        )
    return {
        "kind": "interference_geometry",
        "length_unit": "mm",
        "coordinate_convention": "right-handed-z-up",
        "solid_policy": "all_relevant_solids",
        "bodies": [loaded[body["body_id"]][2] for body in payload["bodies"]],
        "interference": records,
    }


def check_interference(step_a: str, pose_a: dict, step_b: str, pose_b: dict) -> dict:
    """In-process boolean intersection of two posed STEP solids (mm^3).

    Convenience/unit-test entry point using the legacy pose shape
    ({"translation_mm", "rotation_quat"} as [w, x, y, z]).  Production
    interference always runs through the contained subprocess protocol above.
    """
    import cadquery as cq

    def _posed(step_path: str, pose: dict):
        if not isinstance(pose, dict) or set(pose) != {"translation_mm", "rotation_quat"}:
            raise ValueError("interference pose must explicitly name translation and rotation")
        translation = pose["translation_mm"]
        quaternion = pose["rotation_quat"]
        if (
            not isinstance(translation, list)
            or len(translation) != 3
            or not isinstance(quaternion, list)
            or len(quaternion) != 4
            or any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                for value in [*translation, *quaternion]
            )
            or any(abs(value) > _MAX_ABS_COORDINATE_MM for value in translation)
        ):
            raise ValueError("interference pose vectors are invalid")
        w, x, y, z = quaternion
        norm = math.sqrt(w * w + x * x + y * y + z * z)
        if abs(norm - 1.0) > 1e-6:
            raise ValueError("interference rotation_quat must be a unit quaternion")
        w = max(-1.0, min(1.0, w))
        angle_deg = math.degrees(2.0 * math.acos(w))
        scale = math.sqrt(max(0.0, 1.0 - w * w))
        axis = (1.0, 0.0, 0.0) if scale < 1e-9 else (x / scale, y / scale, z / scale)
        solids = cq.importers.importStep(step_path).solids().vals()
        if not solids:
            raise ValueError("interference STEP contains no solid bodies")
        if any(not solid.isValid() for solid in solids):
            raise ValueError("interference STEP contains an invalid solid body")
        shape = solids[0] if len(solids) == 1 else cq.Compound.makeCompound(solids)
        return shape.moved(cq.Location(cq.Vector(*translation), cq.Vector(*axis), angle_deg))

    common = _posed(step_a, pose_a).intersect(_posed(step_b, pose_b))
    return {"common_volume_mm3": float(common.Volume()) if common else 0.0}


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m cad_runner.interference CONFIG.json")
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
