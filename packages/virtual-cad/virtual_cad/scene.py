"""Preview scene JSON (REALITY_CHECK phase 10). NOT the source of truth —
a render of the design state for humans: component nodes with world matrices,
mesh artifact refs (STL, three.js-loadable), interface markers, failed-check
markers, and bounding boxes.

Axis note for viewers: Lattice is Z-up; three.js defaults Y-up. The scene
declares `"up": "z"` and viewers must rotate accordingly.

Scene v2 additions (scene_version=2):
- "exploded": per-node world-space offset vector for exploded view
- "camera_presets": {"iso", "front", "top"} derived from assembly bbox
- markers carry "kind_color" hint based on interface kind / failure status
- interference overlay markers when chk-interference failures are present
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

from assembly_graph import Pose
from assembly_graph.patterns import expand_pattern
from common.rundir import RunDir
from design_state import (
    Artifact,
    Attempt,
    Component,
    InputArtifact,
    Interface,
    PartSpec,
    ValidationResult,
)

from .catalog_identity import (
    CAMERA_CATALOG_ARTIFACT_ID,
    CAMERA_CATALOG_ENVELOPE_MM,
    CAMERA_CATALOG_PATH,
    CAMERA_CATALOG_SHA256,
    CAMERA_CATALOG_SIZE_BYTES,
    CAMERA_INTERFACE_SCOPE,
    camera_catalog_provenance,
)

SCENE_VERSION = 2

# Colour hints -----------------------------------------------------------------
_KIND_COLORS: dict[str, str] = {
    "interface": "#4a90d9",
    "failed": "#d0021b",
}


def _matrix4(pose: Pose) -> list[float]:
    """Column-major 4x4 from Pose (three.js Matrix4.fromArray order)."""
    w, x, y, z = pose.q
    tx, ty, tz = pose.t
    # rotation matrix from quaternion (row-major r[i][j])
    r = [
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
    ]
    return [r[0][0], r[1][0], r[2][0], 0.0,
            r[0][1], r[1][1], r[2][1], 0.0,
            r[0][2], r[1][2], r[2][2], 0.0,
            tx, ty, tz, 1.0]


def _world_pos(pose: Pose) -> tuple[float, float, float]:
    return pose.t[0], pose.t[1], pose.t[2]


def _centroid(positions: list[tuple[float, float, float]]) -> tuple[float, float, float]:
    if not positions:
        return (0.0, 0.0, 0.0)
    n = len(positions)
    return (sum(p[0] for p in positions) / n,
            sum(p[1] for p in positions) / n,
            sum(p[2] for p in positions) / n)


def _normalize_or_fallback(
    dx: float, dy: float, dz: float, fallback: tuple[float, float, float] = (0.0, 0.0, 30.0)
) -> tuple[float, float, float]:
    mag = math.sqrt(dx * dx + dy * dy + dz * dz)
    if mag < 1e-9:
        return fallback
    return (dx / mag, dy / mag, dz / mag)


def _exploded_offset(
    world_pos: tuple[float, float, float],
    centroid: tuple[float, float, float],
    exploded_distance: float,
) -> list[float]:
    """Return offset vector = normalize(pos - centroid) * exploded_distance."""
    dx = world_pos[0] - centroid[0]
    dy = world_pos[1] - centroid[1]
    dz = world_pos[2] - centroid[2]
    nx, ny, nz = _normalize_or_fallback(dx, dy, dz)
    return [round(nx * exploded_distance, 4),
            round(ny * exploded_distance, 4),
            round(nz * exploded_distance, 4)]


def _assembly_bbox(
    poses: list[Pose],
    component_bboxes: list[tuple[float, float, float] | None],
    bbox_centers: list[tuple[float, float, float]],
) -> dict[str, list[float]]:
    """Return the world AABB of every exact local bounding-box corner."""
    if not poses:
        return {"min": [-1.0, -1.0, -1.0], "max": [1.0, 1.0, 1.0]}
    xs, ys, zs = [], [], []
    for pose, bbox, center in zip(poses, component_bboxes, bbox_centers, strict=True):
        half_extents = tuple(value / 2.0 for value in bbox) if bbox else (0.0, 0.0, 0.0)
        for x_sign in (-1.0, 1.0):
            for y_sign in (-1.0, 1.0):
                for z_sign in (-1.0, 1.0):
                    local = (
                        center[0] + x_sign * half_extents[0],
                        center[1] + y_sign * half_extents[1],
                        center[2] + z_sign * half_extents[2],
                    )
                    world = pose.apply(local)
                    xs.append(world[0])
                    ys.append(world[1])
                    zs.append(world[2])
    return {
        "min": [min(xs), min(ys), min(zs)],
        "max": [max(xs), max(ys), max(zs)],
    }


def _camera_presets(bbox: dict[str, list[float]]) -> dict[str, dict[str, list[float]]]:
    """Derive iso / front / top camera presets from assembly bounding box."""
    mn = bbox["min"]
    mx = bbox["max"]
    cx = (mn[0] + mx[0]) / 2.0
    cy = (mn[1] + mx[1]) / 2.0
    cz = (mn[2] + mx[2]) / 2.0
    center = [round(cx, 3), round(cy, 3), round(cz, 3)]

    # characteristic size for camera distance
    size = max(mx[0] - mn[0], mx[1] - mn[1], mx[2] - mn[2], 1.0)
    d = size * 2.0

    iso_pos = [round(cx + d * 0.707, 3), round(cy + d * 0.707, 3), round(cz + d * 0.707, 3)]
    front_pos = [round(cx, 3), round(cy - d, 3), round(cz, 3)]
    top_pos = [round(cx, 3), round(cy, 3), round(cz + d, 3)]

    return {
        "iso": {"position": iso_pos, "target": center},
        "front": {"position": front_pos, "target": center},
        "top": {"position": top_pos, "target": center},
    }


def _positive_dimensions(value: Any) -> tuple[float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    try:
        dimensions = tuple(float(item) for item in value)
    except (TypeError, ValueError):
        return None
    if any(not math.isfinite(item) or item <= 0.0 for item in dimensions):
        return None
    return dimensions[0], dimensions[1], dimensions[2]


def _dimensions_from_bounds(minimum: Any, maximum: Any) -> tuple[float, float, float] | None:
    if (
        not isinstance(minimum, (list, tuple))
        or not isinstance(maximum, (list, tuple))
        or len(minimum) != 3
        or len(maximum) != 3
    ):
        return None
    try:
        dimensions = tuple(float(maximum[i]) - float(minimum[i]) for i in range(3))
    except (TypeError, ValueError):
        return None
    return _positive_dimensions(dimensions)


def _bbox_dimensions(value: Any) -> tuple[float, float, float] | None:
    """Read dimensions from a structured geometry measurement, never a label."""
    direct = _positive_dimensions(value)
    if direct is not None:
        return direct
    if isinstance(value, (list, tuple)) and len(value) == 6:
        return _dimensions_from_bounds(value[:3], value[3:])
    if not isinstance(value, dict):
        return None

    for key in ("size_mm", "dimensions_mm", "extents_mm", "size", "dimensions", "extents"):
        dimensions = _positive_dimensions(value.get(key))
        if dimensions is not None:
            return dimensions

    for keys in (
        ("xlen", "ylen", "zlen"),
        ("x_len", "y_len", "z_len"),
        ("x", "y", "z"),
        ("width_mm", "depth_mm", "height_mm"),
    ):
        if all(key in value for key in keys):
            dimensions = _positive_dimensions([value[key] for key in keys])
            if dimensions is not None:
                return dimensions

    for min_key, max_key in (("min", "max"), ("minimum", "maximum")):
        dimensions = _dimensions_from_bounds(value.get(min_key), value.get(max_key))
        if dimensions is not None:
            return dimensions

    for keys in (
        ("xmin", "ymin", "zmin", "xmax", "ymax", "zmax"),
        ("min_x", "min_y", "min_z", "max_x", "max_y", "max_z"),
    ):
        if all(key in value for key in keys):
            return _dimensions_from_bounds(
                [value[keys[0]], value[keys[1]], value[keys[2]]],
                [value[keys[3]], value[keys[4]], value[keys[5]]],
            )
    return None


def _finite_vector3(value: Any) -> tuple[float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    try:
        vector = tuple(float(item) for item in value)
    except (TypeError, ValueError):
        return None
    if any(not math.isfinite(item) for item in vector):
        return None
    return vector[0], vector[1], vector[2]


def _bbox_center(value: Any) -> tuple[float, float, float] | None:
    """Read the local center of the same measured bounds used for dimensions."""
    if isinstance(value, (list, tuple)) and len(value) == 6:
        minimum = _finite_vector3(value[:3])
        maximum = _finite_vector3(value[3:])
    elif isinstance(value, dict):
        minimum = maximum = None
        for min_key, max_key in (("min", "max"), ("minimum", "maximum")):
            minimum = _finite_vector3(value.get(min_key))
            maximum = _finite_vector3(value.get(max_key))
            if minimum is not None and maximum is not None:
                break
        if minimum is None or maximum is None:
            for keys in (
                ("xmin", "ymin", "zmin", "xmax", "ymax", "zmax"),
                ("min_x", "min_y", "min_z", "max_x", "max_y", "max_z"),
            ):
                if all(key in value for key in keys):
                    minimum = _finite_vector3([value[key] for key in keys[:3]])
                    maximum = _finite_vector3([value[key] for key in keys[3:]])
                    break
    else:
        return None
    if minimum is None or maximum is None:
        return None
    if any(maximum[index] <= minimum[index] for index in range(3)):
        return None
    return tuple((minimum[index] + maximum[index]) / 2.0 for index in range(3))


def _measured_bbox(measured: dict[str, Any]) -> tuple[float, float, float] | None:
    for key in ("bbox_mm", "bounding_box_mm", "bounds_mm", "bbox", "bounds"):
        dimensions = _bbox_dimensions(measured.get(key))
        if dimensions is not None:
            return dimensions
    return _bbox_dimensions(measured)


def _measured_bbox_center(measured: dict[str, Any]) -> tuple[float, float, float]:
    for key in ("bbox_mm", "bounding_box_mm", "bounds_mm", "bbox", "bounds"):
        center = _bbox_center(measured.get(key))
        if center is not None:
            return center
    return _bbox_center(measured) or (0.0, 0.0, 0.0)


def _evidence_field(reference: Any, field: str) -> Any:
    if isinstance(reference, dict):
        return reference.get(field)
    return getattr(reference, field, None)


def _evidence_summary(result: ValidationResult) -> list[dict[str, Any]]:
    return [
        {
            "artifact": _evidence_field(reference, "artifact"),
            "artifact_kind": _evidence_field(reference, "artifact_kind"),
            "sha256": _evidence_field(reference, "sha256"),
            "producer": _evidence_field(reference, "producer"),
            "generation": _evidence_field(reference, "generation"),
        }
        for reference in result.evidence
    ]


def _reference_result(
    component: Component,
    results: list[ValidationResult],
) -> ValidationResult | None:
    for result in results:
        if (
            result.check == "chk-reference-geometry"
            and result.status == "pass"
            and result.target.get("component") == component.id
            and result.measured.get("component") == component.id
            and result.measured.get("input_sha256") == component.geometry.sha256
        ):
            return result
    return None


def _run_file_bytes(
    rundir: RunDir | None,
    relative_path: str,
    expected_sha256: str,
) -> bytes | None:
    if rundir is None or not isinstance(relative_path, str):
        return None
    relative = Path(relative_path)
    if relative.is_absolute() or "\\" in relative_path:
        return None
    root = Path(rundir.root).resolve()
    unresolved = root / relative
    if unresolved.is_symlink():
        return None
    try:
        path = unresolved.resolve(strict=True)
        path.relative_to(root)
    except (FileNotFoundError, ValueError):
        return None
    if not path.is_file():
        return None
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        return None
    return data


def _camera_interface_scope_is_authenticated(
    component: Component,
    input_artifact: InputArtifact,
    result: ValidationResult,
    artifacts_by_id: dict[str, Artifact],
    run_id: str,
    rundir: RunDir | None,
) -> bool:
    """Admit the controller-owned camera coupon only at interface scope.

    The STEP is a measurement coupon for the mounting board and four holes,
    not a model of the complete camera.  Both its immutable input provenance
    and the hash-bound reference result must independently state that scope.
    """

    measured_bbox = _measured_bbox(result.measured)
    bound_evidence: dict[str, Artifact] = {}
    for reference in result.evidence:
        artifact = artifacts_by_id.get(_evidence_field(reference, "artifact"))
        artifact_kind = _evidence_field(reference, "artifact_kind")
        if (
            artifact is not None
            and artifact.kind == artifact_kind
            and artifact.run == run_id
            and not artifact.stale
            and artifact.sha256 == _evidence_field(reference, "sha256")
            and artifact.producer == _evidence_field(reference, "producer")
            and artifact.producer == "controller.reference"
            and _evidence_field(reference, "run") == run_id
            and _evidence_field(reference, "generation") == result.state_version
            and _run_file_bytes(rundir, artifact.path, artifact.sha256) is not None
        ):
            bound_evidence[artifact_kind] = artifact
    facts_artifact = bound_evidence.get("facts")
    step_artifact = bound_evidence.get("step")
    input_bytes = _run_file_bytes(
        rundir,
        input_artifact.path,
        input_artifact.sha256,
    )
    facts_bytes = (
        _run_file_bytes(rundir, facts_artifact.path, facts_artifact.sha256)
        if facts_artifact is not None
        else None
    )
    try:
        facts_payload = json.loads(facts_bytes) if facts_bytes is not None else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        facts_payload = None
    posed_export = result.measured.get("posed_export")
    stored_posed_export = (
        facts_payload.get("posed_export")
        if isinstance(facts_payload, dict)
        else None
    )
    return (
        component.id == "cmp-picam-hq"
        and component.kind == "reference"
        and component.source == {
            "library": "lattice-std",
            "key": "rpi-hq-cam-v1",
        }
        and component.geometry.kind == "step_ref"
        and component.geometry.approval == "catalog_approved"
        and component.geometry.input_artifact == CAMERA_CATALOG_ARTIFACT_ID
        and component.geometry.sha256 == CAMERA_CATALOG_SHA256
        and component.geometry.target_frame == "frm-picam"
        and component.geometry.target_interface == "ifc-picam-holes"
        and component.geometry.translation_mm == (0.0, 0.0, 0.0)
        and component.geometry.rotation_quat_wxyz == (1.0, 0.0, 0.0, 0.0)
        and input_artifact.id == CAMERA_CATALOG_ARTIFACT_ID
        and input_artifact.kind == "reference_step"
        and input_artifact.path == CAMERA_CATALOG_PATH
        and input_artifact.sha256 == CAMERA_CATALOG_SHA256
        and input_artifact.provenance == camera_catalog_provenance()
        and input_bytes is not None
        and len(input_bytes) == CAMERA_CATALOG_SIZE_BYTES
        and result.measured.get("input_sha256") == input_artifact.sha256
        and result.measured.get("artifact_id") == input_artifact.id
        and result.measured.get("source_sha256") == input_artifact.sha256
        and result.measured.get("reference_scope") == CAMERA_INTERFACE_SCOPE
        and result.run == run_id
        and result.producer == "controller.reference"
        and result.requires_geometry_evidence is True
        and result.state_version is not None
        and facts_artifact is not None
        and step_artifact is not None
        and isinstance(facts_payload, dict)
        and facts_payload.get("artifact_id") == input_artifact.id
        and facts_payload.get("source_sha256") == input_artifact.sha256
        and facts_payload.get("reference_scope") == CAMERA_INTERFACE_SCOPE
        and isinstance(posed_export, dict)
        and posed_export.get("sha256") == step_artifact.sha256
        and posed_export.get("reimport_verified") is True
        and isinstance(stored_posed_export, dict)
        and stored_posed_export.get("sha256") == step_artifact.sha256
        and stored_posed_export.get("reimport_verified") is True
        and measured_bbox is not None
        and all(
            math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-7)
            for actual, expected in zip(
                measured_bbox,
                (38.0, 38.0, 1.6),
                strict=True,
            )
        )
    )


def _evidenced_stl(
    result: ValidationResult | None,
    artifacts_by_id: dict[str, Artifact],
    run_id: str,
) -> Artifact | None:
    if result is None:
        return None
    for reference in result.evidence:
        if _evidence_field(reference, "artifact_kind") != "stl":
            continue
        artifact = artifacts_by_id.get(_evidence_field(reference, "artifact"))
        if (
            artifact is not None
            and artifact.kind == "stl"
            and artifact.run == run_id
            and not artifact.stale
            and artifact.sha256 == _evidence_field(reference, "sha256")
            and artifact.producer == _evidence_field(reference, "producer")
        ):
            return artifact
    return None


def _component_meshes(
    run_id: str,
    entities_by_id: dict[str, Any],
    store_entities: list[Any],
    artifacts_by_id: dict[str, Artifact],
) -> dict[str, Artifact]:
    """Resolve generated meshes through Attempt -> PartSpec -> Component IDs."""
    candidates: dict[str, list[tuple[int, Artifact]]] = {}
    for entity in store_entities:
        if not isinstance(entity, Attempt) or entity.run != run_id:
            continue
        part_spec = entities_by_id.get(entity.part_spec)
        if not isinstance(part_spec, PartSpec):
            continue
        for artifact_id in entity.geometry_artifacts:
            artifact = artifacts_by_id.get(artifact_id)
            if (
                artifact is not None
                and artifact.kind == "stl"
                and artifact.run == run_id
                and artifact.producer == entity.id
                and not artifact.stale
            ):
                # The attempt says which occurrence it staged. Its spec may be shared
                # by several occurrences of one part, so keying on the spec alone
                # collapses them onto a single mesh and loses every occurrence but
                # one. Attempts recorded before occurrences existed carry no
                # component, and those still fall back to the spec.
                component_id = entity.component or part_spec.component
                candidates.setdefault(component_id, []).append((entity.index, artifact))
    return {
        component_id: max(component_candidates, key=lambda item: (item[0], item[1].id))[1]
        for component_id, component_candidates in candidates.items()
    }


def _artifact_provenance(artifact: Artifact) -> dict[str, Any]:
    return {
        "artifact": artifact.id,
        "artifact_kind": artifact.kind,
        "sha256": artifact.sha256,
        "producer": artifact.producer,
    }


def _json_value(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


def build_scene(
    run_id: str,
    entities: list,
    poses: dict[str, Pose],
    store,
    rundir: RunDir | None,
    results: list[ValidationResult],
    *,
    exploded_distance: float = 30.0,
) -> dict[str, Any]:
    by_id = {e.id: e for e in entities}
    components = [e for e in entities if isinstance(e, Component)]
    store_entities = list(store.all_entities())
    entities_by_id = {entity.id: entity for entity in [*store_entities, *entities]}
    artifacts_by_id = {
        entity.id: entity
        for entity in store_entities
        if isinstance(entity, Artifact)
    }
    generated_meshes = _component_meshes(
        run_id,
        entities_by_id,
        store_entities,
        artifacts_by_id,
    )

    # Collect world positions for centroid / bbox calculation
    component_positions: list[tuple[float, float, float]] = []
    component_poses: list[Pose] = []
    component_bboxes: list[tuple[float, float, float] | None] = []
    bbox_centers: list[tuple[float, float, float]] = []
    prepared_nodes: list[dict[str, Any]] = []
    for c in components:
        pose = poses.get(c.id, Pose())
        position = _world_pos(pose)
        component_positions.append(position)
        component_poses.append(pose)

        mesh_artifact = generated_meshes.get(c.id)
        bbox_mm = tuple(c.geometry.bbox_mm) if c.geometry.bbox_mm else None
        bbox_source = "declared" if bbox_mm is not None else "missing"
        representation = "mesh" if mesh_artifact is not None else (
            "declared_bbox" if bbox_mm is not None else "none"
        )
        representation_reason = None
        provenance: dict[str, Any] = {
            "geometry_kind": c.geometry.kind,
            "component_source": dict(c.source),
        }
        bbox_provenance = None
        bbox_center_mm = (0.0, 0.0, 0.0)

        if mesh_artifact is not None:
            provenance["mesh"] = _artifact_provenance(mesh_artifact)

        if c.geometry.kind == "step_ref":
            input_artifact = entities_by_id.get(c.geometry.input_artifact)
            input_matches_binding = (
                isinstance(input_artifact, InputArtifact)
                and input_artifact.sha256 == c.geometry.sha256
            )
            result = _reference_result(c, results) if input_matches_binding else None
            input_scope = (
                input_artifact.provenance.get("scope")
                if isinstance(input_artifact, InputArtifact)
                and isinstance(input_artifact.provenance, dict)
                else None
            )
            measurement_scope = (
                result.measured.get("reference_scope")
                if result is not None
                else None
            )
            scoped_claim = input_scope is not None or measurement_scope is not None
            camera_interface_scope = (
                isinstance(input_artifact, InputArtifact)
                and result is not None
                and _camera_interface_scope_is_authenticated(
                    c,
                    input_artifact,
                    result,
                    artifacts_by_id,
                    run_id,
                    rundir,
                )
            )
            if camera_interface_scope:
                bbox_mm = CAMERA_CATALOG_ENVELOPE_MM
                bbox_center_mm = (0.0, 0.0, 0.0)
                mesh_artifact = None
            elif scoped_claim:
                # An asserted partial/reference scope without exact agreement
                # cannot become full-component scene geometry.
                bbox_mm = None
                bbox_center_mm = (0.0, 0.0, 0.0)
                mesh_artifact = None
            else:
                bbox_mm = _measured_bbox(result.measured) if result is not None else None
                bbox_center_mm = (
                    _measured_bbox_center(result.measured)
                    if result is not None and bbox_mm is not None
                    else (0.0, 0.0, 0.0)
                )
                mesh_artifact = _evidenced_stl(result, artifacts_by_id, run_id)
            provenance = {
                "geometry_kind": "step_ref",
                "component_source": dict(c.source),
                "approval": c.geometry.approval,
                "input_artifact": c.geometry.input_artifact,
                "input_sha256": c.geometry.sha256,
                "input_provenance": (
                    dict(input_artifact.provenance) if input_matches_binding else None
                ),
                "source_datum": _json_value(c.geometry.source_datum),
                "target_frame": c.geometry.target_frame,
                "target_interface": getattr(c.geometry, "target_interface", None),
                "coordinate_convention": c.geometry.coordinate_convention,
            }
            if scoped_claim:
                provenance["scope_agreement"] = {
                    "input": input_scope,
                    "measurement": measurement_scope,
                    "authenticated": camera_interface_scope,
                }
            if result is not None:
                measurement = {
                    "result": result.id,
                    "check": result.check,
                    "producer": result.producer,
                    "generation": result.state_version,
                    "evidence": _evidence_summary(result),
                }
                provenance["measurement"] = measurement
                if bbox_mm is not None and not camera_interface_scope:
                    bbox_provenance = measurement
            if camera_interface_scope:
                declared_envelope = {
                    "bbox_mm": list(CAMERA_CATALOG_ENVELOPE_MM),
                    "catalog_key": "rpi-hq-cam-v1",
                    "evidence_status": "declared_unmeasured",
                }
                provenance["interface_measurement"] = provenance.pop("measurement")
                provenance["declared_envelope"] = declared_envelope
                bbox_provenance = declared_envelope
                bbox_source = "declared_unmeasured"
                representation = "declared_bbox"
                representation_reason = (
                    "mounting-interface-only STEP evidence is not a full camera model; "
                    "showing the declared, unmeasured catalog envelope"
                )
            elif scoped_claim:
                bbox_source = "missing"
                representation = "none"
                representation_reason = (
                    "reference scope provenance does not agree with authenticated "
                    "validation evidence"
                )
            elif mesh_artifact is not None:
                representation = "mesh"
                provenance["mesh"] = _artifact_provenance(mesh_artifact)
            elif bbox_mm is not None:
                representation = "measured_bbox"
            else:
                representation = "none"
                representation_reason = (
                    "reference geometry has no registered STL or measured bounding box"
                )
            if not scoped_claim:
                bbox_source = "measured" if bbox_mm is not None else "missing"

        component_bboxes.append(bbox_mm)
        bbox_centers.append(bbox_center_mm)
        prepared_nodes.append(
            {
                "component": c,
                "pose": pose,
                "position": position,
                "bbox_mm": bbox_mm,
                "bbox_center_mm": bbox_center_mm,
                "bbox_source": bbox_source,
                "bbox_provenance": bbox_provenance,
                "mesh_artifact": mesh_artifact,
                "representation": representation,
                "representation_reason": representation_reason,
                "representation_provenance": provenance,
            }
        )

    centroid = _centroid(component_positions)
    bbox = _assembly_bbox(component_poses, component_bboxes, bbox_centers)
    camera_presets = _camera_presets(bbox)

    nodes = []
    for prepared in prepared_nodes:
        c = prepared["component"]
        pos = prepared["position"]
        bb = prepared["bbox_mm"]
        pose = prepared["pose"]
        mesh_artifact = prepared["mesh_artifact"]
        offset = _exploded_offset(pos, centroid, exploded_distance)
        nodes.append({
            "id": c.id, "name": c.name, "kind": c.kind,
            "matrix": _matrix4(pose),
            "mesh": mesh_artifact.path if mesh_artifact is not None else None,
            "mesh_artifact": mesh_artifact.id if mesh_artifact is not None else None,
            "bbox_mm": list(bb) if bb else None,
            "bbox_center_mm": list(prepared["bbox_center_mm"]),
            "bbox_source": prepared["bbox_source"],
            "bbox_provenance": prepared["bbox_provenance"],
            "representation": prepared["representation"],
            "representation_reason": prepared["representation_reason"],
            "representation_provenance": prepared["representation_provenance"],
            "exploded": offset,
        })

    markers = []
    for e in entities:
        if isinstance(e, Interface):
            comp_pose = poses.get(e.component, Pose())
            origin = e.spec.get("origin_in_frame", [0, 0, 0])
            world = comp_pose.apply(tuple(origin))
            markers.append({
                "type": "interface",
                "id": e.id,
                "kind": e.kind,
                "component": e.component,
                "position": [round(v, 3) for v in world],
                "holes": ([list(p) for p in expand_pattern(e.spec)]
                          if e.spec.get("pattern") else []),
                "kind_color": _KIND_COLORS["interface"],
            })

    failures = []
    for r in results:
        if r.status != "fail":
            continue
        target_id = next(iter(r.target.values()), None)
        pos = None
        if target_id and target_id in by_id and isinstance(by_id[target_id], Interface):
            ifc = by_id[target_id]
            comp_pose = poses.get(ifc.component, Pose())
            pos = [round(v, 3) for v in comp_pose.apply(
                tuple(ifc.spec.get("origin_in_frame", [0, 0, 0])))]
        failures.append({
            "type": "failed_check",
            "check": r.check,
            "target": target_id,
            "message": r.message,
            "position": pos,
            "kind_color": _KIND_COLORS["failed"],
        })

        # Interference overlay markers — extract pair targets from chk-interference failures
        if r.check == "chk-interference":
            pair_targets = list(r.target.values())
            if len(pair_targets) >= 2:
                markers.append({
                    "type": "interference",
                    "pair": pair_targets,
                    "check": r.check,
                    "message": r.message,
                    "kind_color": _KIND_COLORS["failed"],
                })

    return {
        "scene_version": SCENE_VERSION,
        "run": run_id,
        "up": "z",
        "units": "mm",
        "nodes": nodes,
        "markers": markers,
        "failures": failures,
        "validation": [
            {
                "id": result.id,
                "check": result.check,
                "status": result.status,
                "severity": result.severity,
                "target": result.target,
                "producer": result.producer,
                "generation": result.state_version,
                "measured": result.measured,
                "expected": result.expected,
                "tolerance": result.tolerance,
                "evidence": [
                    ref.model_dump(mode="json")
                    if hasattr(ref, "model_dump")
                    else ref
                    for ref in result.evidence
                ],
                "message": result.message,
            }
            for result in results
        ],
        "camera_presets": camera_presets,
        "assembly_bbox": bbox,
    }
