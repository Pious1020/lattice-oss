"""Independent OpenCascade measurements for admitted STEP geometry."""

from __future__ import annotations

import hashlib
import math
import os
import stat
import tempfile
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any


MAX_STEP_BYTES = 64 * 1024 * 1024
MAX_FACE_COUNT = 100_000
MAX_TOPOLOGY_ROOT_NODES = 100_000
MAX_AUTOMATIC_WALL_PROBES = 256
MAX_HOLE_FEATURES = 4096
MAX_HOLE_PROBES = 256
MAX_HOLE_PROBE_PAIRS = 65_536
MAX_WALL_INTERSECTIONS = 4096
MAX_PRISMATIC_WALL_FACES = 256
MAX_PRISMATIC_PAIR_SOLUTIONS = 256
PRISMATIC_FACE_SAMPLES_PER_AXIS = 8
MAX_ABS_COORDINATE_MM = 1_000_000.0
MAX_LENGTH_MM = 2_000_000.0
MAX_FACE_VERTICES = 10_000
CYLINDER_CIRCUMFERENCE_SAMPLES = 64
_HASH_CHUNK_SIZE = 1024 * 1024
_GEOMETRIC_TOLERANCE_MM = 1e-7
_MIN_VOLUME_MM3 = _GEOMETRIC_TOLERANCE_MM**3
_FEATURE_MERGE_TOLERANCE_MM = 1e-6
_ANGULAR_COVERAGE_TOLERANCE_RADIANS = 1e-5
_MAX_ERROR_MESSAGE_BYTES = 2048
_MAX_ERROR_TYPE_BYTES = 128
_MAX_SAFE_ERROR_ARGS = 8
MEASUREMENT_METHOD_VERSION = "occ-step-measurement/v2"

# Written out rather than imported: this module runs inside the containment boundary,
# where design_state is not importable. `design_state.wall_scopes` holds the same
# string, and a test asserts the two agree rather than letting them drift.
_WALL_SCOPE_EXACT_RIGHT_CIRCULAR_CYLINDER = "exact_right_circular_cylinder"


@dataclass(frozen=True)
class SolidSelection:
    """One valid solid and its deterministic path through imported topology."""

    solid: Any
    topology_path: tuple[int, ...]


class StepMeasurementError(ValueError):
    """A STEP or loaded shape cannot yield trustworthy measurements."""


def _exact_finite_float(value: object, *, error: str) -> float:
    """Return an exact built-in numeric value without custom coercion hooks."""

    if type(value) not in {int, float}:
        raise StepMeasurementError(error)
    try:
        result = float(value)
    except OverflowError as exc:
        raise StepMeasurementError(error) from exc
    if not math.isfinite(result):
        raise StepMeasurementError(error)
    return result


def _bounded_exact_text(value: object, *, limit: int) -> str | None:
    """Return a UTF-8 byte-bounded exact string/bytes value without callbacks."""

    if type(value) is str:
        encoded = value[:limit].encode("utf-8", errors="replace")
    elif type(value) is bytes:
        encoded = value[:limit]
    else:
        return None
    decoded = encoded[:limit].decode("utf-8", errors="replace")
    return decoded.encode("utf-8")[:limit].decode("utf-8", errors="ignore")


def _bounded_error(
    error: BaseException, *, limit: int = _MAX_ERROR_MESSAGE_BYTES
) -> str:
    """Extract bounded exception text without invoking attacker-controlled ``__str__``."""

    args = BaseException.args.__get__(error)
    if type(args) is tuple:
        for index in range(min(len(args), _MAX_SAFE_ERROR_ARGS)):
            message = _bounded_exact_text(args[index], limit=limit)
            if message:
                return message
    return "exception message unavailable"


def _bounded_error_type(
    error: BaseException, *, limit: int = _MAX_ERROR_TYPE_BYTES
) -> str:
    """Return a bounded concrete exception name without metaclass callbacks."""

    name = type.__getattribute__(type(error), "__name__")
    bounded = _bounded_exact_text(name, limit=limit)
    return bounded or "Exception"


def _finite_number(value: object, *, field: str) -> float:
    result = _exact_finite_float(
        value,
        error=f"{field} must be a finite number",
    )
    if abs(result) > MAX_ABS_COORDINATE_MM:
        raise StepMeasurementError(f"{field} exceeds the coordinate bound")
    return result


def _length_number(value: object, *, field: str) -> float:
    result = _exact_finite_float(
        value,
        error=f"{field} must be a finite length",
    )
    if abs(result) > MAX_LENGTH_MM:
        raise StepMeasurementError(f"{field} exceeds the length bound")
    return result


def _vector3(value: object, *, field: str, normalize: bool = False) -> list[float]:
    if type(value) not in {list, tuple} or len(value) != 3:
        raise StepMeasurementError(f"{field} must contain exactly three numbers")
    result = [
        _finite_number(component, field=f"{field}[{index}]")
        for index, component in enumerate(value)
    ]
    if normalize:
        norm = math.sqrt(sum(component * component for component in result))
        if norm <= _GEOMETRIC_TOLERANCE_MM:
            raise StepMeasurementError(f"{field} must be a non-zero direction")
        result = [component / norm for component in result]
    return result


def select_single_solid(loaded: Any) -> Any:
    """Return one valid solid while rejecting free or additional root topology."""

    if loaded is None:
        raise StepMeasurementError("geometry loader returned no shape")

    import cadquery as cq

    cadquery_shape_types = {
        cq.Compound,
        cq.Edge,
        cq.Face,
        cq.Shape,
        cq.Shell,
        cq.Solid,
        cq.Vertex,
        cq.Wire,
    }
    pending = []
    if type(loaded) is cq.Workplane:
        try:
            roots = loaded.vals()
            if type(roots) is not list:
                raise StepMeasurementError(
                    "geometry loader returned an invalid root collection"
                )
            if len(roots) > MAX_TOPOLOGY_ROOT_NODES:
                raise StepMeasurementError(
                    "verified STEP exceeds the topology-node limit"
                )
            for root in roots:
                if type(root) not in cadquery_shape_types:
                    raise StepMeasurementError(
                        "geometry loader returned an unsupported root shape"
                    )
                pending.append(root.wrapped)
        except StepMeasurementError:
            raise
        except Exception as exc:
            raise StepMeasurementError(
                "geometry loader returned unreadable root shapes"
            ) from exc
    elif type(loaded) in cadquery_shape_types:
        pending.append(loaded.wrapped)
    else:
        raise StepMeasurementError(
            "geometry loader returned an unsupported CadQuery object"
        )

    from OCP.TopAbs import TopAbs_COMPOUND, TopAbs_COMPSOLID, TopAbs_SOLID
    from OCP.TopoDS import (
        TopoDS_CompSolid,
        TopoDS_Compound,
        TopoDS_Edge,
        TopoDS_Face,
        TopoDS_Iterator,
        TopoDS_Shape,
        TopoDS_Shell,
        TopoDS_Solid,
        TopoDS_Vertex,
        TopoDS_Wire,
    )
    wrapped_shape_types = {
        TopoDS_CompSolid,
        TopoDS_Compound,
        TopoDS_Edge,
        TopoDS_Face,
        TopoDS_Shape,
        TopoDS_Shell,
        TopoDS_Solid,
        TopoDS_Vertex,
        TopoDS_Wire,
    }
    pending.reverse()

    solids: list[Any] = []
    rejected_types: set[str] = set()
    visited_nodes = 0
    while pending:
        wrapped = pending.pop()
        visited_nodes += 1
        if visited_nodes > MAX_TOPOLOGY_ROOT_NODES:
            raise StepMeasurementError("verified STEP exceeds the topology-node limit")
        if type(wrapped) not in wrapped_shape_types:
            raise StepMeasurementError(
                "verified STEP contains an unsupported root topology wrapper"
            )
        try:
            is_null = wrapped.IsNull()
            if type(is_null) is not bool:
                raise StepMeasurementError(
                    "verified STEP topology returned an invalid null state"
                )
            if is_null:
                rejected_types.add("Null")
                continue
            shape_type = wrapped.ShapeType()
            if type(shape_type) is not type(TopAbs_SOLID):
                raise StepMeasurementError(
                    "verified STEP topology returned an invalid shape type"
                )
        except StepMeasurementError:
            raise
        except Exception as exc:
            raise StepMeasurementError(
                "verified STEP contains unreadable root topology"
            ) from exc
        if shape_type == TopAbs_SOLID:
            cast_solid = cq.Shape.cast(wrapped)
            if type(cast_solid) is not cq.Solid:
                raise StepMeasurementError(
                    "geometry cast returned an invalid CadQuery solid wrapper"
                )
            solids.append(cast_solid)
            continue
        if shape_type in {TopAbs_COMPOUND, TopAbs_COMPSOLID}:
            iterator = TopoDS_Iterator(wrapped)
            children = []
            while True:
                more = iterator.More()
                if type(more) is not bool:
                    raise StepMeasurementError(
                        "verified STEP compound iterator returned an invalid state"
                    )
                if not more:
                    break
                child = iterator.Value()
                if type(child) not in wrapped_shape_types:
                    raise StepMeasurementError(
                        "verified STEP compound iterator returned an invalid child"
                    )
                children.append(child)
                if visited_nodes + len(pending) + len(children) > MAX_TOPOLOGY_ROOT_NODES:
                    raise StepMeasurementError(
                        "verified STEP exceeds the topology-node limit"
                    )
                advancement = iterator.Next()
                if advancement is not None:
                    raise StepMeasurementError(
                        "verified STEP compound iterator returned an invalid advancement"
                    )
            if not children:
                rejected_types.add("EmptyAggregate")
                continue
            pending.extend(reversed(children))
            continue
        try:
            rejected_types.add(cq.Shape.cast(wrapped).ShapeType())
        except Exception:
            rejected_types.add(str(shape_type))

    if len(solids) != 1:
        raise StepMeasurementError(
            "verified STEP must contain exactly one solid body; "
            f"measured {len(solids)}"
        )
    if rejected_types:
        topology = ", ".join(sorted(rejected_types))
        raise StepMeasurementError(
            "verified STEP contains free non-solid topology outside its solid body: "
            f"{topology}"
        )
    solid = solids[0]
    validity_method = getattr(solid, "isValid", None)
    if not callable(validity_method):
        raise StepMeasurementError("verified STEP contains an invalid solid")
    validity = validity_method()
    if type(validity) is not bool or not validity:
        raise StepMeasurementError("verified STEP contains an invalid solid")
    faces = solid.Faces()
    if type(faces) is not list:
        raise StepMeasurementError(
            "verified STEP returned an invalid face collection"
        )
    if len(faces) > MAX_FACE_COUNT:
        raise StepMeasurementError("verified STEP exceeds the face-count limit")
    return solid


def select_solid_set(loaded: Any) -> list[SolidSelection]:
    """Return every valid solid in deterministic topology order.

    Unlike :func:`select_single_solid`, this is the assembly/reference intake
    policy.  It recursively preserves nested compounds, rejects free non-solid
    roots, and never treats the first solid as authoritative.
    """

    if loaded is None:
        raise StepMeasurementError("geometry loader returned no shape")

    import cadquery as cq
    from OCP.TopAbs import TopAbs_COMPOUND, TopAbs_COMPSOLID, TopAbs_SOLID
    from OCP.TopoDS import (
        TopoDS_CompSolid,
        TopoDS_Compound,
        TopoDS_Edge,
        TopoDS_Face,
        TopoDS_Iterator,
        TopoDS_Shape,
        TopoDS_Shell,
        TopoDS_Solid,
        TopoDS_Vertex,
        TopoDS_Wire,
    )

    cq_types = {
        cq.Compound,
        cq.Edge,
        cq.Face,
        cq.Shape,
        cq.Shell,
        cq.Solid,
        cq.Vertex,
        cq.Wire,
    }
    wrapped_types = {
        TopoDS_CompSolid,
        TopoDS_Compound,
        TopoDS_Edge,
        TopoDS_Face,
        TopoDS_Shape,
        TopoDS_Shell,
        TopoDS_Solid,
        TopoDS_Vertex,
        TopoDS_Wire,
    }
    pending: list[tuple[Any, tuple[int, ...]]] = []
    if type(loaded) is cq.Workplane:
        try:
            roots = loaded.vals()
        except Exception as exc:
            raise StepMeasurementError(
                "geometry loader returned unreadable root shapes"
            ) from exc
        if type(roots) is not list:
            raise StepMeasurementError(
                "geometry loader returned an invalid root collection"
            )
        if len(roots) > MAX_TOPOLOGY_ROOT_NODES:
            raise StepMeasurementError("verified STEP exceeds the topology-node limit")
        for root_index, root in enumerate(roots):
            if type(root) not in cq_types:
                raise StepMeasurementError(
                    "geometry loader returned an unsupported root shape"
                )
            pending.append((root.wrapped, (root_index,)))
    elif type(loaded) in cq_types:
        pending.append((loaded.wrapped, (0,)))
    else:
        raise StepMeasurementError(
            "geometry loader returned an unsupported CadQuery object"
        )

    pending.reverse()
    selected: list[SolidSelection] = []
    rejected_types: set[str] = set()
    visited_nodes = 0
    total_faces = 0
    while pending:
        wrapped, topology_path = pending.pop()
        visited_nodes += 1
        if visited_nodes > MAX_TOPOLOGY_ROOT_NODES:
            raise StepMeasurementError("verified STEP exceeds the topology-node limit")
        if type(wrapped) not in wrapped_types:
            raise StepMeasurementError(
                "verified STEP contains an unsupported root topology wrapper"
            )
        try:
            is_null = wrapped.IsNull()
            shape_type = wrapped.ShapeType()
        except Exception as exc:
            raise StepMeasurementError(
                "verified STEP contains unreadable root topology"
            ) from exc
        if type(is_null) is not bool or type(shape_type) is not type(TopAbs_SOLID):
            raise StepMeasurementError(
                "verified STEP topology returned an invalid state"
            )
        if is_null:
            rejected_types.add("Null")
            continue
        if shape_type == TopAbs_SOLID:
            solid = cq.Shape.cast(wrapped)
            if type(solid) is not cq.Solid:
                raise StepMeasurementError(
                    "geometry cast returned an invalid CadQuery solid wrapper"
                )
            try:
                is_valid = solid.isValid()
                faces = solid.Faces()
            except Exception as exc:
                raise StepMeasurementError(
                    "verified STEP contains an unreadable solid"
                ) from exc
            if type(is_valid) is not bool or not is_valid:
                raise StepMeasurementError("verified STEP contains an invalid solid")
            if type(faces) is not list:
                raise StepMeasurementError(
                    "verified STEP returned an invalid face collection"
                )
            total_faces += len(faces)
            if total_faces > MAX_FACE_COUNT:
                raise StepMeasurementError("verified STEP exceeds the face-count limit")
            selected.append(SolidSelection(solid=solid, topology_path=topology_path))
            continue
        if shape_type in {TopAbs_COMPOUND, TopAbs_COMPSOLID}:
            iterator = TopoDS_Iterator(wrapped)
            children: list[Any] = []
            while iterator.More():
                child = iterator.Value()
                if type(child) not in wrapped_types:
                    raise StepMeasurementError(
                        "verified STEP compound iterator returned an invalid child"
                    )
                children.append(child)
                if visited_nodes + len(pending) + len(children) > MAX_TOPOLOGY_ROOT_NODES:
                    raise StepMeasurementError(
                        "verified STEP exceeds the topology-node limit"
                    )
                iterator.Next()
            if not children:
                rejected_types.add("EmptyAggregate")
                continue
            for child_index in range(len(children) - 1, -1, -1):
                pending.append(
                    (children[child_index], (*topology_path, child_index))
                )
            continue
        try:
            rejected_types.add(cq.Shape.cast(wrapped).ShapeType())
        except Exception:
            rejected_types.add(str(shape_type))

    if not selected:
        raise StepMeasurementError("verified STEP contains no solid bodies")
    if rejected_types:
        topology = ", ".join(sorted(rejected_types))
        raise StepMeasurementError(
            "verified STEP contains free non-solid topology outside its solid bodies: "
            f"{topology}"
        )
    return selected


def measure_bounding_box(solid: Any) -> dict[str, Any]:
    """Return explicit axis bounds and dimensions in millimetres."""

    try:
        box = solid.BoundingBox()
    except Exception as exc:
        raise StepMeasurementError("solid bounding box could not be measured") from exc
    names = ("xmin", "xmax", "ymin", "ymax", "zmin", "zmax")
    values = {
        name: _finite_number(getattr(box, name), field=f"bounding_box.{name}")
        for name in names
    }
    extents = {
        "x_size": values["xmax"] - values["xmin"],
        "y_size": values["ymax"] - values["ymin"],
        "z_size": values["zmax"] - values["zmin"],
    }
    if any(extent <= _GEOMETRIC_TOLERANCE_MM for extent in extents.values()):
        raise StepMeasurementError(
            "solid bounding box has no resolvable positive three-axis extent"
        )
    return {
        "x_min": values["xmin"],
        "x_max": values["xmax"],
        "y_min": values["ymin"],
        "y_max": values["ymax"],
        "z_min": values["zmin"],
        "z_max": values["zmax"],
        **extents,
    }


def _canonical_direction(values: Sequence[float]) -> list[float]:
    direction = _vector3(values, field="oriented bounding-box direction", normalize=True)
    first = next((value for value in direction if abs(value) > 1e-12), 1.0)
    return [-value for value in direction] if first < 0.0 else direction


def measure_oriented_bounding_box(shape: Any) -> dict[str, Any]:
    """Return a deterministic OpenCascade oriented bound in millimetres."""

    try:
        from OCP.Bnd import Bnd_OBB
        from OCP.BRepBndLib import BRepBndLib

        obb = Bnd_OBB()
        BRepBndLib.AddOBB_s(shape.wrapped, obb, True, True, True)
        is_void = obb.IsVoid()
        if type(is_void) is not bool or is_void:
            raise StepMeasurementError("oriented bounding box is void")
        center_xyz = obb.Center()
        raw_axes = [obb.XDirection(), obb.YDirection(), obb.ZDirection()]
        raw_half_sizes = [obb.XHSize(), obb.YHSize(), obb.ZHSize()]
        center = _vector3(
            [center_xyz.X(), center_xyz.Y(), center_xyz.Z()],
            field="oriented_bounding_box.center_mm",
        )
        axes = [
            _canonical_direction([axis.X(), axis.Y(), axis.Z()])
            for axis in raw_axes
        ]
        half_sizes = [
            _length_number(value, field=f"oriented_bounding_box.half_size[{index}]")
            for index, value in enumerate(raw_half_sizes)
        ]
    except StepMeasurementError:
        raise
    except Exception as exc:
        raise StepMeasurementError(
            "oriented bounding box could not be measured"
        ) from exc
    if any(value <= _GEOMETRIC_TOLERANCE_MM for value in half_sizes):
        raise StepMeasurementError(
            "oriented bounding box has no resolvable positive three-axis extent"
        )
    # OBB axes have no semantic X/Y/Z identity.  Sort longest-first with a
    # lexicographic tie breaker so repeated imports serialize identically.
    ordered = sorted(
        zip(half_sizes, axes, strict=True),
        key=lambda item: (-round(item[0], 12), tuple(round(v, 12) for v in item[1])),
    )
    return {
        "center_mm": center,
        "axes": [axis for _half_size, axis in ordered],
        "size_mm": [2.0 * half_size for half_size, _axis in ordered],
        "method": "OpenCascade.BRepBndLib.AddOBB(optimal=true)",
        "method_version": MEASUREMENT_METHOD_VERSION,
        "uncertainty_mm": _GEOMETRIC_TOLERANCE_MM,
    }


def evaluate_bound_condition(
    measured_facts: Mapping[str, Any], expected: Mapping[str, Any]
) -> dict[str, Any]:
    """Compare AABB or OBB dimensions against an explicit mm tolerance."""

    required = {"bound_kind", "length_unit", "size_mm", "tolerance_mm"}
    if type(measured_facts) is not dict or type(expected) is not dict:
        raise StepMeasurementError("bound evidence and expectation must be objects")
    if set(expected) != required:
        raise StepMeasurementError("bound expectation has an invalid protocol shape")
    if expected["length_unit"] != "mm":
        raise StepMeasurementError("bound expectation length_unit must be 'mm'")
    kind = expected["bound_kind"]
    if kind not in {"axis_aligned", "oriented"}:
        raise StepMeasurementError("bound_kind must be axis_aligned or oriented")
    expected_size = _vector3(expected["size_mm"], field="expected bound size_mm")
    if any(value <= 0.0 for value in expected_size):
        raise StepMeasurementError("expected bound dimensions must be positive")
    tolerance = _length_number(
        expected["tolerance_mm"], field="expected bound tolerance_mm"
    )
    if tolerance < 0.0 or tolerance >= min(expected_size):
        raise StepMeasurementError(
            "bound tolerance must be non-negative and smaller than every dimension"
        )
    if kind == "axis_aligned":
        bounds = measured_facts.get("bounding_box_mm")
        if type(bounds) is not dict:
            raise StepMeasurementError("axis-aligned bound evidence is missing")
        actual_size = [
            _length_number(bounds.get(field), field=f"bounding_box_mm.{field}")
            for field in ("x_size", "y_size", "z_size")
        ]
    else:
        bounds = measured_facts.get("oriented_bounding_box_mm")
        if type(bounds) is not dict:
            raise StepMeasurementError("oriented bound evidence is missing")
        actual_size = _vector3(bounds.get("size_mm"), field="oriented bound size_mm")
        actual_size = sorted(actual_size, reverse=True)
        expected_size = sorted(expected_size, reverse=True)
    errors = [actual - target for actual, target in zip(actual_size, expected_size, strict=True)]
    passed = all(abs(error) <= tolerance for error in errors)
    return {
        "status": "pass" if passed else "fail",
        "applicability": "applicable",
        "bound_kind": kind,
        "expected_size_mm": expected_size,
        "observed_size_mm": actual_size,
        "errors_mm": errors,
        "tolerance_mm": tolerance,
        "length_unit": "mm",
        "measurement_method_version": measured_facts.get(
            "measurement_method_version", MEASUREMENT_METHOD_VERSION
        ),
    }


def _solid_transform(solid: Any) -> dict[str, Any]:
    """Serialize a solid's retained TopLoc transform without losing identity."""

    try:
        transform = solid.wrapped.Location().Transformation()
        matrix = [
            [
                _finite_number(
                    transform.Value(row, column),
                    field=f"solid transform[{row - 1}][{column - 1}]",
                )
                for column in range(1, 5)
            ]
            for row in range(1, 4)
        ]
    except Exception as exc:
        raise StepMeasurementError("solid transform could not be read") from exc
    return {
        "matrix_3x4": matrix,
        "coordinate_convention": "right-handed-z-up",
        "length_unit": "mm",
    }


def _solid_identity_record(
    selection: SolidSelection,
    *,
    artifact_sha256: str | None,
    ordinal: int,
) -> dict[str, Any]:
    solid = selection.solid
    bounds = measure_bounding_box(solid)
    oriented = measure_oriented_bounding_box(solid)
    volume = measure_volume(solid)
    center = _point_tuple(solid.Center(), field=f"solids[{ordinal}].center_of_mass_mm")
    path_text = "/".join(str(value) for value in selection.topology_path)
    identity_seed = f"{artifact_sha256 or 'unbound-loaded-shape'}:{path_text}:{ordinal}"
    solid_id = f"solid-{hashlib.sha256(identity_seed.encode()).hexdigest()[:20]}"
    # This is a duplicate-detection signature, not the durable identity.  It
    # intentionally ignores placement while retaining enough invariants to
    # flag coincident or repeated reference bodies for explicit policy.
    signature_payload = (
        round(volume, 9),
        tuple(round(value, 9) for value in sorted(oriented["size_mm"])),
        len(solid.Faces()),
    )
    geometry_fingerprint = hashlib.sha256(repr(signature_payload).encode()).hexdigest()
    return {
        "solid_id": solid_id,
        "topology_path": f"root/{path_text}",
        "topology_ordinal": ordinal,
        "artifact_sha256": artifact_sha256,
        "geometry_fingerprint": geometry_fingerprint,
        "source_transform": _solid_transform(solid),
        "aabb_mm": bounds,
        "obb_mm": oriented,
        "center_of_mass_mm": center,
        "volume_mm3": volume,
        "is_valid": True,
    }


# Every scalar this function can emit. Declared as a closed set so the value is a
# BOUNDED payload: one namespace crosses the containment boundary instead of a new
# key per measurement, and a downstream contract does not need migrating every time
# the catalogue grows. A name absent from a given part (a hole diameter on a part
# with no holes) is simply not present, and a requirement nominating it is then
# undecidable rather than quietly passed.
SCALAR_MEASUREMENT_NAMES: tuple[str, ...] = (
    "surface_area_mm2",
    "face_count",
    "edge_count",
    "vertex_count",
    "planar_face_count",
    "cylindrical_face_count",
    "conical_face_count",
    "spherical_face_count",
    "toroidal_face_count",
    "freeform_face_count",
    "oriented_size_max_mm",
    "oriented_size_mid_mm",
    "oriented_size_min_mm",
    "center_of_mass_x_mm",
    "center_of_mass_y_mm",
    "center_of_mass_z_mm",
    "largest_hole_diameter_mm",
    "smallest_hole_diameter_mm",
    "deepest_hole_mm",
    "distinct_hole_diameter_count",
    "minimum_wall_thickness_mm",
    "inner_boundary_count",
    "bounding_box_fill_ratio",
    "convex_hull_fill_ratio",
)

_FACE_TYPE_SCALARS = {
    "PLANE": "planar_face_count",
    "CYLINDER": "cylindrical_face_count",
    "CONE": "conical_face_count",
    "SPHERE": "spherical_face_count",
    "TORUS": "toroidal_face_count",
}


def _inner_boundary_count(faces: Sequence[Any]) -> int:
    """Count interior boundary loops across a solid's faces.

    THE SHAPE-INDEPENDENT OPENING MEASUREMENT. `hole_count` measures accessible
    CYLINDRICAL holes, so a rectangular cutout is invisible to it -- measured
    2026-07-31, an enclosure bezel briefed "plate cutout opening" was refused with
    `nominated hole_count: measured 0 against a minimum of 1` for a cutout that was
    there. The catalogue simply had no way to measure a non-circular opening.

    An interior loop is one that is not the face's outer wire, so it is exactly the
    boundary of a void in that face -- of any shape whatsoever. Calibrated against
    known geometry: a through opening contributes 2 (it breaks two faces), a blind
    pocket 1, and a solid body 0. A round hole and a rectangular cutout of the same
    depth are indistinguishable here, which is the point.
    """

    from OCP.BRepTools import BRepTools

    total = 0
    for face in faces:
        try:
            outer = BRepTools.OuterWire_s(face.wrapped)
            for wire in face.Wires():
                if not wire.wrapped.IsSame(outer):
                    total += 1
        except Exception as exc:
            raise StepMeasurementError(
                "face boundary loops could not be enumerated for the scalar census"
            ) from exc
    return total

# Tessellation used ONLY for the convexity measure. Coarse on purpose: convexity is a
# global property and does not need a fine mesh, and a fine one is expensive on parts
# that already tessellate to hundreds of thousands of triangles.
_CONVEXITY_TESSELLATION_TOLERANCE_MM = 0.05


def measure_convex_hull_fill_ratio(shapes: Sequence[Any]) -> float | None:
    """Volume divided by the volume of its own convex hull.

    THE SHAPE-INDEPENDENT ONE. `bounding_box_fill_ratio` needs to know what value to
    expect, and that expectation differs per primitive -- a cylinder is pi/4, a sphere
    pi/6 -- so using it means carrying a table of shapes, which is a product family in
    disguise. This needs no table at all:

        block 1.0   cylinder 1.0   sphere 1.0   cone 1.0    <- every CONVEX shape
        plate with a hole 0.95     L-bracket 0.53     ring 0.36

    Every convex solid scores 1.0 whatever shape it is, and the ratio falls exactly as
    concave features appear. It measures one universal property -- does this part have
    any concavity at all -- rather than "is this the particular shape I expected".

    Both volumes come from the SAME triangles. Comparing a BREP volume against a hull of
    the tessellation makes a sphere read 1.0018, a solid larger than its own convex
    hull, which is impossible and would have to be explained away. Taking both from one
    mesh removes the artifact instead of tolerating it.

    Returns None when it cannot be computed. A missing measurement is honest; a
    fabricated one is not.
    """

    try:
        import numpy
        from scipy.spatial import ConvexHull
    except ImportError:
        return None
    points: list[Any] = []
    mesh_volume = 0.0
    for shape in shapes:
        try:
            # CadQuery tessellation can expand curved-face bounds on the
            # source wrapper.  Work on a copy so scalar evidence does not
            # invalidate the earlier axis-aligned measurements.
            vertices, faces = shape.copy().tessellate(
                _CONVEXITY_TESSELLATION_TOLERANCE_MM
            )
        except Exception:  # noqa: BLE001 - an untessellatable solid yields no ratio
            return None
        if not vertices or not faces:
            return None
        array = numpy.array([[p.x, p.y, p.z] for p in vertices], dtype=float)
        index = numpy.array(faces, dtype=int)
        a, b, c = array[index[:, 0]], array[index[:, 1]], array[index[:, 2]]
        # Divergence theorem over the same triangles the hull will see.
        mesh_volume += abs(
            float(numpy.einsum("ij,ij->i", a, numpy.cross(b, c)).sum()) / 6.0
        )
        points.append(array)
    if not points:
        return None
    try:
        hull_volume = float(ConvexHull(numpy.vstack(points)).volume)
    except Exception:  # noqa: BLE001 - degenerate or coplanar geometry has no hull
        return None
    if not math.isfinite(hull_volume) or hull_volume <= 0.0:
        return None
    ratio = mesh_volume / hull_volume
    # A solid cannot exceed its own convex hull. Anything above 1 is measurement error,
    # and recording it -- even clamped -- would launder that error into evidence.
    if not math.isfinite(ratio) or not 0.0 < ratio <= 1.0 + 1e-6:
        return None
    return min(ratio, 1.0)

def measure_scalars(
    shapes: Sequence[Any],
    *,
    holes: Sequence[Mapping[str, Any]],
    center_of_mass_mm: Sequence[float],
    oriented_size_mm: Sequence[float],
    minimum_wall_thickness_mm: float | None,
    volume_mm3: float | None = None,
) -> dict[str, float]:
    """Derive bounded scalar measurements from geometry already loaded.

    These are not new capabilities. Face types, areas and hole geometry are all read
    off the same kernel objects the existing measurements use; they were simply never
    exposed, so a requirement about them could not be settled either way.

    Only finite numbers are emitted. A scalar that cannot be computed is OMITTED
    rather than defaulted, because a default is an invented measurement and would let
    a requirement pass against a number nobody took.
    """

    scalars: dict[str, float] = {}
    inner_boundaries = 0
    counts = dict.fromkeys(_FACE_TYPE_SCALARS.values(), 0)
    freeform = 0
    area = 0.0
    faces = edges = vertices = 0
    for shape in shapes:
        # No best-effort here. A census that skips one solid still emits counts, and
        # those counts are then WRONG rather than missing -- a part would report
        # `planar_face_count` too low and a requirement would be measured against a
        # number nobody actually took. Partial evidence is worse than none.
        try:
            solid_faces = shape.Faces()
            edges += len(shape.Edges())
            vertices += len(shape.Vertices())
        except Exception as exc:
            raise StepMeasurementError(
                "solid topology could not be enumerated for the scalar census"
            ) from exc
        faces += len(solid_faces)
        inner_boundaries += _inner_boundary_count(solid_faces)
        for face in solid_faces:
            try:
                area += float(face.Area())
                geometry_type = str(face.geomType())
            except Exception as exc:
                raise StepMeasurementError(
                    "face geometry could not be typed for the scalar census"
                ) from exc
            name = _FACE_TYPE_SCALARS.get(geometry_type)
            if name is None:
                freeform += 1
            else:
                counts[name] += 1
    if faces:
        scalars["inner_boundary_count"] = float(inner_boundaries)
        scalars.update({name: float(value) for name, value in counts.items()})
        scalars["freeform_face_count"] = float(freeform)
        scalars["face_count"] = float(faces)
        scalars["edge_count"] = float(edges)
        scalars["vertex_count"] = float(vertices)
        if math.isfinite(area) and area > 0.0:
            scalars["surface_area_mm2"] = area
    # HOW MUCH OF ITS OWN BOUNDING BOX THE PART ACTUALLY FILLS.
    #
    # A plain rectangular block scores exactly 1.0. Every shaped part scores less, and
    # the primitives land on their analytic values: a cylinder is pi/4 = 0.7854, a
    # sphere pi/6 = 0.5236. So this is the number that separates "the part" from "a
    # block with the right overall size".
    #
    # Measured 2026-07-31: a cheaper authoring model produced 10/10 parts with correct
    # bounding box, volume and watertightness that VISION refused 7 times, three of them
    # on `whole_artifact` -- dimensionally right, visually wrong. Every existing scalar
    # was blind to it. This one is not, and it is arithmetic rather than a model's
    # opinion of a render.
    if volume_mm3 is not None and all(
        isinstance(value, (int, float)) and not isinstance(value, bool)
        for value in oriented_size_mm
    ):
        extents = [float(value) for value in oriented_size_mm]
        envelope = 1.0
        for extent in extents:
            envelope *= extent
        if math.isfinite(envelope) and envelope > 0.0 and math.isfinite(float(volume_mm3)):
            ratio = float(volume_mm3) / envelope
            # A ratio above 1 means the solid is larger than the box containing it,
            # which is impossible; recording it would launder a measurement error into
            # evidence. Omitted rather than clamped.
            if 0.0 < ratio <= 1.0 + 1e-9:
                scalars["bounding_box_fill_ratio"] = min(ratio, 1.0)
    convexity = measure_convex_hull_fill_ratio(shapes)
    if convexity is not None:
        scalars["convex_hull_fill_ratio"] = convexity
    ordered = sorted(
        float(value)
        for value in oriented_size_mm
        if isinstance(value, (int, float)) and math.isfinite(float(value))
    )
    if len(ordered) == 3:
        scalars["oriented_size_min_mm"] = ordered[0]
        scalars["oriented_size_mid_mm"] = ordered[1]
        scalars["oriented_size_max_mm"] = ordered[2]
    for axis, value in zip(("x", "y", "z"), center_of_mass_mm):
        if isinstance(value, (int, float)) and math.isfinite(float(value)):
            scalars[f"center_of_mass_{axis}_mm"] = float(value)
    diameters = sorted(
        float(hole["diameter_mm"])
        for hole in holes
        if isinstance(hole.get("diameter_mm"), (int, float))
        and math.isfinite(float(hole["diameter_mm"]))
    )
    if diameters:
        scalars["smallest_hole_diameter_mm"] = diameters[0]
        scalars["largest_hole_diameter_mm"] = diameters[-1]
        # Rounded before counting: two nominally identical holes differ in the
        # eleventh decimal, and a raw set would report every hole as distinct.
        scalars["distinct_hole_diameter_count"] = float(
            len({round(value, 6) for value in diameters})
        )
    depths = [
        float(hole["length_mm"])
        for hole in holes
        if isinstance(hole.get("length_mm"), (int, float))
        and math.isfinite(float(hole["length_mm"]))
    ]
    if depths:
        scalars["deepest_hole_mm"] = max(depths)
    if isinstance(minimum_wall_thickness_mm, (int, float)) and math.isfinite(
        float(minimum_wall_thickness_mm)
    ):
        scalars["minimum_wall_thickness_mm"] = float(minimum_wall_thickness_mm)
    unknown = set(scalars) - set(SCALAR_MEASUREMENT_NAMES)
    if unknown:
        raise StepMeasurementError(
            f"scalar measurement census emitted undeclared names: {sorted(unknown)}"
        )
    return scalars


def measure_volume(solid: Any) -> float:
    """Return a positive finite solid volume in cubic millimetres."""

    try:
        raw_volume = solid.Volume()
    except Exception as exc:
        raise StepMeasurementError("solid volume could not be measured") from exc
    volume = _exact_finite_float(
        raw_volume,
        error="solid must have positive bounded finite volume",
    )
    if (
        not math.isfinite(volume)
        or volume <= _MIN_VOLUME_MM3
        or volume > 1e18
    ):
        raise StepMeasurementError("solid must have positive bounded finite volume")
    return volume


def _point_tuple(value: Any, *, field: str) -> list[float]:
    try:
        raw = value.toTuple()
    except Exception as exc:
        raise StepMeasurementError(f"{field} is not a point/vector") from exc
    return _vector3(raw, field=field)


def _has_complete_cylindrical_circumference(
    face: Any, *, face_index: int
) -> bool:
    """Return whether a cylindrical face covers one closed revolution.

    A concave cylindrical patch is not necessarily a hole: an edge notch or
    open groove has the same surface and orientation as a bore.  Require both
    a near-2pi trimmed U extent and membership samples around the full
    circumference.  The fixed sample count bounds work on adversarial faces;
    sampling cell midpoints avoids classifying points exactly on a seam.
    """

    try:
        from OCP.BRepClass import BRepClass_FaceClassifier
        from OCP.BRepTools import BRepTools
        from OCP.TopAbs import TopAbs_IN, TopAbs_ON
        from OCP.gp import gp_Pnt2d

        raw_bounds = BRepTools.UVBounds_s(face.wrapped)
        if type(raw_bounds) not in {list, tuple} or len(raw_bounds) != 4:
            raise StepMeasurementError(
                f"cylindrical face {face_index} has non-finite parameter bounds"
            )
        u_min, u_max, v_min, v_max = (
            _exact_finite_float(
                value,
                error=(
                    f"cylindrical face {face_index} has non-finite parameter bounds"
                ),
            )
            for value in raw_bounds
        )
        u_span = u_max - u_min
        if v_max - v_min <= _GEOMETRIC_TOLERANCE_MM:
            raise StepMeasurementError(
                f"cylindrical face {face_index} has no positive axial extent"
            )
        if not math.isclose(
            u_span,
            math.tau,
            rel_tol=0.0,
            abs_tol=_ANGULAR_COVERAGE_TOLERANCE_RADIANS,
        ):
            return False

        v_midpoint = (v_min + v_max) / 2.0
        classifier = BRepClass_FaceClassifier()
        for sample_index in range(CYLINDER_CIRCUMFERENCE_SAMPLES):
            fraction = (sample_index + 0.5) / CYLINDER_CIRCUMFERENCE_SAMPLES
            classifier.Perform(
                face.wrapped,
                gp_Pnt2d(u_min + math.tau * fraction, v_midpoint),
                _GEOMETRIC_TOLERANCE_MM,
            )
            state = classifier.State()
            if type(state) is not type(TopAbs_IN) or state not in {
                TopAbs_IN,
                TopAbs_ON,
            }:
                return False
        return True
    except StepMeasurementError:
        raise
    except Exception as exc:
        raise StepMeasurementError(
            f"cylindrical face {face_index} circumference could not be classified"
        ) from exc


def _cylinder_feature(face: Any, *, face_index: int) -> dict[str, Any] | None:
    try:
        if face.geomType() != "CYLINDER":
            return None
        circumference_complete = _has_complete_cylindrical_circumference(
            face, face_index=face_index
        )
        cylinder = face._geomAdaptor().Cylinder()
        radius = _exact_finite_float(
            cylinder.Radius(),
            error=f"cylindrical face {face_index} has invalid radius",
        )
        axis = cylinder.Axis()
        origin = axis.Location()
        direction = axis.Direction()
        axis_vector = _vector3(
            [direction.X(), direction.Y(), direction.Z()],
            field=f"faces[{face_index}].axis",
            normalize=True,
        )
        surface_center = _point_tuple(
            face.Center(), field=f"faces[{face_index}].surface_center"
        )
        axis_origin = _vector3(
            [origin.X(), origin.Y(), origin.Z()],
            field=f"faces[{face_index}].axis_origin",
        )
        axial_offset = sum(
            (surface_center[index] - axis_origin[index]) * axis_vector[index]
            for index in range(3)
        )
        center = _vector3(
            [
                axis_origin[index] + axial_offset * axis_vector[index]
                for index in range(3)
            ],
            field=f"faces[{face_index}].axis_center",
        )
        face_vertices = face.Vertices()
        if type(face_vertices) is not list:
            raise StepMeasurementError(
                f"cylindrical face {face_index} returned an invalid vertex collection"
            )
        if len(face_vertices) > MAX_FACE_VERTICES:
            raise StepMeasurementError(
                f"cylindrical face {face_index} exceeds the vertex-count limit"
            )
        vertices = [
            _point_tuple(vertex.Center(), field=f"faces[{face_index}].vertex")
            for vertex in face_vertices
        ]
        projections = [
            sum(point[index] * axis_vector[index] for index in range(3))
            for point in vertices
        ]
        length = max(projections) - min(projections) if projections else 0.0
        from OCP.TopAbs import TopAbs_REVERSED

        internal = face.wrapped.Orientation() == TopAbs_REVERSED
    except Exception as exc:
        raise StepMeasurementError(
            f"cylindrical face {face_index} could not be measured"
        ) from exc
    diameter = radius * 2.0
    if (
        not math.isfinite(radius)
        or radius <= 0.0
        or not math.isfinite(diameter)
        or diameter > MAX_LENGTH_MM
    ):
        raise StepMeasurementError(f"cylindrical face {face_index} has invalid radius")
    if (
        not math.isfinite(length)
        or length <= _GEOMETRIC_TOLERANCE_MM
        or length > MAX_LENGTH_MM
    ):
        raise StepMeasurementError(f"cylindrical face {face_index} has invalid length")
    return {
        "axis": axis_vector,
        "center_mm": center,
        "circumferential_coverage_complete": circumference_complete,
        "diameter_mm": diameter,
        "face_index": face_index,
        "face_indices": [face_index],
        "feature_kind": "cylindrical_hole_candidate",
        "is_internal": internal,
        "length_mm": length,
        "radius_mm": radius,
    }


def _conical_feature(face: Any, *, face_index: int) -> dict[str, Any] | None:
    """Measure one full internal conical face for countersink classification."""

    try:
        if face.geomType() != "CONE":
            return None
        if not _has_complete_cylindrical_circumference(face, face_index=face_index):
            return None
        cone = face._geomAdaptor().Cone()
        axis = cone.Axis()
        origin = axis.Location()
        direction = axis.Direction()
        axis_vector = _canonical_axis(
            [direction.X(), direction.Y(), direction.Z()]
        )
        axis_origin = _vector3(
            [origin.X(), origin.Y(), origin.Z()],
            field=f"faces[{face_index}].cone_axis_origin",
        )
        vertices = face.Vertices()
        if type(vertices) is not list or not vertices or len(vertices) > MAX_FACE_VERTICES:
            raise StepMeasurementError(
                f"conical face {face_index} has an invalid vertex collection"
            )
        points = [
            _point_tuple(vertex.Center(), field=f"faces[{face_index}].vertex")
            for vertex in vertices
        ]
        projections = [
            sum((point[i] - axis_origin[i]) * axis_vector[i] for i in range(3))
            for point in points
        ]
        radial_distances = []
        for point, projection in zip(points, projections, strict=True):
            radial = [
                point[i] - (axis_origin[i] + projection * axis_vector[i])
                for i in range(3)
            ]
            radial_distances.append(math.sqrt(sum(value * value for value in radial)))
        start = min(projections)
        end = max(projections)
        midpoint = (start + end) / 2.0
        center = [axis_origin[i] + midpoint * axis_vector[i] for i in range(3)]
        semi_angle = abs(float(cone.SemiAngle()))
        from OCP.TopAbs import TopAbs_REVERSED

        internal = face.wrapped.Orientation() == TopAbs_REVERSED
    except StepMeasurementError:
        raise
    except Exception as exc:
        raise StepMeasurementError(
            f"conical face {face_index} could not be measured"
        ) from exc
    length = end - start
    minimum_radius = min(radial_distances)
    maximum_radius = max(radial_distances)
    if (
        not internal
        or length <= _GEOMETRIC_TOLERANCE_MM
        or minimum_radius < 0.0
        or maximum_radius <= minimum_radius + _GEOMETRIC_TOLERANCE_MM
        or not 0.0 < semi_angle < math.pi / 2.0
    ):
        return None
    return {
        "axis": axis_vector,
        "center_mm": center,
        "depth_mm": length,
        "diameter_mm": maximum_radius * 2.0,
        "face_index": face_index,
        "face_indices": [face_index],
        "feature_kind": "conical_hole_candidate",
        "included_angle_deg": math.degrees(semi_angle * 2.0),
        "is_internal": True,
        "length_mm": length,
        "major_diameter_mm": maximum_radius * 2.0,
        "minor_diameter_mm": minimum_radius * 2.0,
        "radius_mm": maximum_radius,
    }


def _canonical_axis(axis: Sequence[float]) -> list[float]:
    result = _vector3(axis, field="measured hole axis", normalize=True)
    first_nonzero = next((value for value in result if abs(value) > 1e-9), 1.0)
    return [-value for value in result] if first_nonzero < 0.0 else result


def _coalesce_coaxial_hole_segments(
    features: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Merge duplicate or contiguous equal-diameter faces on one bore axis.

    STEP writers may split one cylindrical bore at coplanar seams. Treating
    every resulting face as a distinct hole inflates hole cardinality and can
    satisfy a multi-hole constraint with one physical bore. Quantized grouping
    keeps this pass O(n log n), while the interval check only joins overlapping
    or touching axial segments. Different-diameter counterbores stay distinct.
    """

    grouped: dict[
        tuple[float, ...],
        list[tuple[float, float, Mapping[str, Any], list[float], list[float]]],
    ] = {}
    for feature in features:
        axis = _canonical_axis(feature["axis"])
        center = _vector3(feature["center_mm"], field="measured hole center")
        length = _length_number(feature["length_mm"], field="measured hole length")
        diameter = _length_number(
            feature["diameter_mm"], field="measured hole diameter"
        )
        if length <= _GEOMETRIC_TOLERANCE_MM or diameter <= 0.0:
            raise StepMeasurementError("measured hole dimensions are invalid")
        center_parameter = sum(center[index] * axis[index] for index in range(3))
        radial_center = [
            center[index] - center_parameter * axis[index] for index in range(3)
        ]
        key = tuple(
            round(value, 6) for value in [*axis, *radial_center, diameter]
        )
        grouped.setdefault(key, []).append(
            (
                center_parameter - length / 2.0,
                center_parameter + length / 2.0,
                feature,
                axis,
                radial_center,
            )
        )

    coalesced: list[dict[str, Any]] = []
    for segments in grouped.values():
        segments.sort(
            key=lambda segment: (
                segment[0],
                segment[1],
                segment[2]["face_index"],
            )
        )
        cluster_start, cluster_end, representative, axis, radial_center = segments[0]
        circumference_complete = bool(
            representative.get("circumferential_coverage_complete")
        )
        face_index = int(representative["face_index"])
        face_indices = set(representative.get("face_indices", [face_index]))

        def append_cluster() -> None:
            midpoint = (cluster_start + cluster_end) / 2.0
            coalesced.append(
                {
                    **representative,
                    "axis": axis,
                    "center_mm": [
                        radial_center[index] + midpoint * axis[index]
                        for index in range(3)
                    ],
                    "circumferential_coverage_complete": circumference_complete,
                    "face_index": face_index,
                    "face_indices": sorted(face_indices),
                    "length_mm": cluster_end - cluster_start,
                }
            )

        for start, end, feature, feature_axis, feature_radial_center in segments[1:]:
            if start <= cluster_end + _FEATURE_MERGE_TOLERANCE_MM:
                cluster_end = max(cluster_end, end)
                circumference_complete = circumference_complete or bool(
                    feature.get("circumferential_coverage_complete")
                )
                face_index = min(face_index, int(feature["face_index"]))
                face_indices.update(
                    feature.get("face_indices", [int(feature["face_index"])])
                )
                continue
            append_cluster()
            cluster_start = start
            cluster_end = end
            representative = feature
            axis = feature_axis
            radial_center = feature_radial_center
            circumference_complete = bool(
                feature.get("circumferential_coverage_complete")
            )
            face_index = int(feature["face_index"])
            face_indices = set(feature.get("face_indices", [face_index]))
        append_cluster()
    return coalesced


def _outer_shell_faces(solid: Any) -> list[Any]:
    """Return a bounded face list from the solid's exterior boundary shell.

    A valid solid may contain additional closed shells around sealed voids.
    Their reversed cylindrical faces are not externally accessible holes and
    must not satisfy hole probes.  Blind, through, and counterbored holes are
    part of the outer shell and remain eligible for measurement.
    """

    try:
        from OCP.BRepClass3d import BRepClass3d
        from OCP.TopAbs import TopAbs_SHELL
        from OCP.TopoDS import TopoDS_Shell
        import cadquery as cq

        wrapped = BRepClass3d.OuterShell_s(solid.wrapped)
        if type(wrapped) is not TopoDS_Shell:
            raise StepMeasurementError(
                "verified STEP solid returned an invalid outer-shell wrapper"
            )
        is_null = wrapped.IsNull()
        if type(is_null) is not bool:
            raise StepMeasurementError(
                "verified STEP outer shell returned an invalid null state"
            )
        shape_type = wrapped.ShapeType()
        if type(shape_type) is not type(TopAbs_SHELL):
            raise StepMeasurementError(
                "verified STEP outer shell returned an invalid shape type"
            )
        if is_null or shape_type != TopAbs_SHELL:
            raise StepMeasurementError(
                "verified STEP solid has no readable outer shell"
            )
        faces = cq.Shape.cast(wrapped).Faces()
    except StepMeasurementError:
        raise
    except Exception as exc:
        raise StepMeasurementError(
            "verified STEP solid outer shell could not be inspected"
        ) from exc
    if type(faces) is not list:
        raise StepMeasurementError(
            "verified STEP outer shell returned an invalid face collection"
        )
    if not faces:
        raise StepMeasurementError("verified STEP solid outer shell has no faces")
    if len(faces) > MAX_FACE_COUNT:
        raise StepMeasurementError(
            "verified STEP outer shell exceeds the face-count limit"
        )
    return faces


def _hole_interval(feature: Mapping[str, Any]) -> tuple[float, float]:
    axis = _canonical_axis(feature["axis"])
    center = _vector3(feature["center_mm"], field="measured hole center")
    length = _length_number(feature["length_mm"], field="measured hole length")
    midpoint = sum(center[index] * axis[index] for index in range(3))
    return midpoint - length / 2.0, midpoint + length / 2.0


def _classify_hole_openness(solid: Any, feature: Mapping[str, Any]) -> dict[str, Any]:
    """Classify an internal cylindrical surface by probing beyond both ends."""

    import cadquery as cq

    axis = _canonical_axis(feature["axis"])
    center = _vector3(feature["center_mm"], field="measured hole center")
    length = _length_number(feature["length_mm"], field="measured hole length")
    epsilon = max(_GEOMETRIC_TOLERANCE_MM * 100.0, length * 1e-8)
    end_states: list[str] = []
    end_points: list[list[float]] = []
    for sign in (-1.0, 1.0):
        boundary = [
            center[index] + sign * axis[index] * length / 2.0
            for index in range(3)
        ]
        beyond = [
            boundary[index] + sign * axis[index] * epsilon
            for index in range(3)
        ]
        try:
            inside = solid.isInside(cq.Vector(*beyond), tolerance=epsilon / 10.0)
        except Exception as exc:
            raise StepMeasurementError(
                "hole end openness could not be classified"
            ) from exc
        if type(inside) is not bool:
            raise StepMeasurementError("hole end openness returned an invalid state")
        end_states.append("closed_by_material" if inside else "open")
        end_points.append(boundary)
    open_count = end_states.count("open")
    through = open_count == 2
    blind = open_count == 1
    circumference_complete = (
        feature.get("circumferential_coverage_complete") is True
    )
    if circumference_complete:
        feature_kind = (
            "through_hole"
            if through
            else "blind_hole" if blind else "closed_internal_bore"
        )
    else:
        feature_kind = (
            "open_profile_through_bore"
            if through
            else "open_profile_blind_bore" if blind else "open_cylindrical_profile"
        )
    return {
        **feature,
        "axis": axis,
        "radius_mm": float(feature["diameter_mm"]) / 2.0,
        "depth_mm": length,
        "through": through,
        "blind": blind,
        "openness": {
            "negative_axis_end": end_states[0],
            "positive_axis_end": end_states[1],
            "end_points_mm": end_points,
            "classification_offset_mm": epsilon,
        },
        "feature_kind": feature_kind,
        "measurement_method": "BREP cylinder and end material classification",
        "measurement_method_version": MEASUREMENT_METHOD_VERSION,
        "uncertainty_mm": max(_GEOMETRIC_TOLERANCE_MM, epsilon / 10.0),
    }


def _same_coaxial_line(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    left_axis = _canonical_axis(left["axis"])
    right_axis = _canonical_axis(right["axis"])
    if abs(sum(a * b for a, b in zip(left_axis, right_axis, strict=True))) < 1.0 - 1e-7:
        return False
    left_center = _vector3(left["center_mm"], field="left hole center")
    right_center = _vector3(right["center_mm"], field="right hole center")
    delta = [right_center[i] - left_center[i] for i in range(3)]
    axial = sum(delta[i] * left_axis[i] for i in range(3))
    radial = [delta[i] - axial * left_axis[i] for i in range(3)]
    return math.sqrt(sum(value * value for value in radial)) <= _FEATURE_MERGE_TOLERANCE_MM


def _decorate_counterbores(features: list[dict[str, Any]]) -> None:
    """Attach larger coaxial cylindrical entry recesses to their pilot bore."""

    for base in features:
        base_diameter = float(base["diameter_mm"])
        base_start, base_end = _hole_interval(base)
        candidates: list[dict[str, Any]] = []
        for recess in features:
            if recess is base or float(recess["diameter_mm"]) <= base_diameter:
                continue
            if not _same_coaxial_line(base, recess):
                continue
            recess_start, recess_end = _hole_interval(recess)
            touches = min(
                abs(base_start - recess_end),
                abs(base_end - recess_start),
                abs(base_start - recess_start),
                abs(base_end - recess_end),
            ) <= max(_FEATURE_MERGE_TOLERANCE_MM * 10.0, 1e-5)
            if not touches or "open" not in recess["openness"].values():
                continue
            candidates.append(recess)
        if not candidates:
            continue
        recess = min(candidates, key=lambda item: float(item["diameter_mm"]))
        recess_start, recess_end = _hole_interval(recess)
        base["cylindrical_depth_mm"] = float(base["depth_mm"])
        base["depth_mm"] = max(base_end, recess_end) - min(base_start, recess_start)
        base["counterbore"] = {
            "diameter_mm": float(recess["diameter_mm"]),
            "radius_mm": float(recess["diameter_mm"]) / 2.0,
            "depth_mm": float(recess["depth_mm"]),
            "face_indices": list(recess.get("face_indices", [])),
            "measurement_method": "coaxial cylindrical feature stack",
            "measurement_method_version": MEASUREMENT_METHOD_VERSION,
        }
        recess["feature_kind"] = "counterbore_recess"
        recess["parent_face_index"] = base["face_index"]


def _decorate_countersinks(
    features: list[dict[str, Any]], cones: Sequence[Mapping[str, Any]]
) -> None:
    """Attach full conical entry faces to their coaxial cylindrical pilot."""

    for cone in cones:
        candidates = [
            feature
            for feature in features
            if _same_coaxial_line(feature, cone)
            and math.isclose(
                float(feature["diameter_mm"]),
                float(cone["minor_diameter_mm"]),
                rel_tol=0.0,
                abs_tol=max(_FEATURE_MERGE_TOLERANCE_MM * 10.0, 1e-4),
            )
        ]
        if not candidates:
            continue
        base = min(
            candidates,
            key=lambda feature: min(
                abs(_hole_interval(feature)[0] - _hole_interval(cone)[1]),
                abs(_hole_interval(feature)[1] - _hole_interval(cone)[0]),
            ),
        )
        separation = min(
            abs(_hole_interval(base)[0] - _hole_interval(cone)[1]),
            abs(_hole_interval(base)[1] - _hole_interval(cone)[0]),
        )
        if separation > max(_FEATURE_MERGE_TOLERANCE_MM * 10.0, 1e-4):
            continue
        base_start, base_end = _hole_interval(base)
        cone_start, cone_end = _hole_interval(cone)
        base["cylindrical_depth_mm"] = float(base["depth_mm"])
        base["depth_mm"] = max(base_end, cone_end) - min(base_start, cone_start)
        base["countersink"] = {
            "major_diameter_mm": float(cone["major_diameter_mm"]),
            "minor_diameter_mm": float(cone["minor_diameter_mm"]),
            "depth_mm": float(cone["depth_mm"]),
            "included_angle_deg": float(cone["included_angle_deg"]),
            "face_indices": list(cone.get("face_indices", [])),
            "measurement_method": "BREP coaxial conical feature stack",
            "measurement_method_version": MEASUREMENT_METHOD_VERSION,
        }


def measure_external_cylindrical_surfaces(solid: Any) -> list[dict[str, Any]]:
    """Every cylindrical surface `measure_cylindrical_surfaces` discards -- a shaft's OD.

    THAT FUNCTION KEEPS ONLY `is_internal=True`. Measured 2026-08-06 by loading a real
    retained artifact.step and asking each face directly:

        .work-driven-shaft   faces 12, geom {CYLINDER: 3, PLANE: 9}
          face 0: diameter 15.0  is_internal=False
          face 3: diameter 14.0  is_internal=False
          face 5: diameter 15.0  is_internal=False
        measure_cylindrical_surfaces -> []

    Three real cylinders, all dropped, and the part is left with no mating feature at all.

    WHY THIS LOOKED WRONG WHEN I FIRST TRIED IT. A cadquery solid built in-process reports
    its OUTER cylinder as `is_internal=True`, so a synthetic fixture makes the existing
    function look like it already returns shaft diameters. A STEP round-trip -- which is what
    every real part is measured from -- reports `False`. The fixture was unrepresentative and
    it made a correct fix look broken; these must be tested against a real artifact.

    WHAT IT UNBLOCKS. `derive_mates` matches a bore to a bore, and every mate a Geneva
    indexer needs is a bore to an outer cylinder: shaft into bearing, pin into slot, hub onto
    shaft. That assembly came out `verified_wrong`, 9 of 16 pairs sharing solid volume, with
    `poses_derived_from_mates: None`, because no part offered an outer diameter.

    SEPARATE KEY, EXISTING FUNCTION UNTOUCHED. `measure_hole_sizes` is built on the internal
    one and `cylindrical_surface_count` is its census; widening it would reclassify every
    part already measured.

    Coaxial segments are NOT coalesced: a stepped shaft is several diameters on one axis and
    each is a distinct seat, as this shaft's 15.0/14.0/15.0 shows.
    """

    import cadquery as cq

    surfaces: list[dict[str, Any]] = []
    for index, face in enumerate(_outer_shell_faces(solid)):
        if type(face) is not cq.Face:
            raise StepMeasurementError(
                "verified STEP outer shell returned an invalid face wrapper"
            )
        feature = _cylinder_feature(face, face_index=index)
        if feature is None or feature["is_internal"]:
            continue
        surfaces.append(feature)
        if len(surfaces) > MAX_HOLE_FEATURES:
            raise StepMeasurementError(
                "verified STEP exceeds the cylindrical-surface limit"
            )
    return sorted(
        surfaces,
        key=lambda item: (
            item["center_mm"][0],
            item["center_mm"][1],
            item["center_mm"][2],
            item["diameter_mm"],
            item["face_index"],
        ),
    )


def measure_cylindrical_surfaces(solid: Any) -> list[dict[str, Any]]:
    """Measure every accessible internal cylindrical surface.

    Interrupted bore profiles are retained with
    ``circumferential_coverage_complete=false``.  Callers therefore can prove
    their radius, axis, center, axial depth, and end openness without silently
    upgrading a slit, keyway, or cross-port into a conventional closed-profile
    hole.
    """

    import cadquery as cq

    features = []
    cones = []
    for index, face in enumerate(_outer_shell_faces(solid)):
        if type(face) is not cq.Face:
            raise StepMeasurementError(
                "verified STEP outer shell returned an invalid face wrapper"
            )
        feature = _cylinder_feature(face, face_index=index)
        if feature is not None and feature["is_internal"]:
            features.append(feature)
            if len(features) > MAX_HOLE_FEATURES:
                raise StepMeasurementError("verified STEP exceeds the hole-feature limit")
        cone = _conical_feature(face, face_index=index)
        if cone is not None:
            cones.append(cone)
            if len(features) + len(cones) > MAX_HOLE_FEATURES:
                raise StepMeasurementError("verified STEP exceeds the hole-feature limit")
    measured = [
        _classify_hole_openness(solid, feature)
        for feature in _coalesce_coaxial_hole_segments(features)
    ]
    return sorted(
        measured,
        key=lambda item: (
            item["center_mm"][0],
            item["center_mm"][1],
            item["center_mm"][2],
            item["diameter_mm"],
            item["face_index"],
        ),
    )


def measure_hole_sizes(solid: Any) -> list[dict[str, Any]]:
    """Measure complete-profile accessible holes and their recess stacks."""

    measured = [
        feature
        for feature in measure_cylindrical_surfaces(solid)
        if feature["circumferential_coverage_complete"] is True
    ]
    # Cones are collected separately because countersinks are not cylindrical.
    cones = []
    for index, face in enumerate(_outer_shell_faces(solid)):
        cone = _conical_feature(face, face_index=index)
        if cone is not None:
            cones.append(cone)
            if len(measured) + len(cones) > MAX_HOLE_FEATURES:
                raise StepMeasurementError("verified STEP exceeds the hole-feature limit")
    _decorate_counterbores(measured)
    _decorate_countersinks(measured, cones)
    return sorted(
        measured,
        key=lambda item: (
            item["center_mm"][0],
            item["center_mm"][1],
            item["center_mm"][2],
            item["diameter_mm"],
            item["face_index"],
        ),
    )


def _wall_intersections(
    solid: Any,
    *,
    point_mm: Sequence[float],
    direction: Sequence[float],
    max_distance_mm: float,
) -> list[tuple[float, list[float]]]:
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt

    origin = _vector3(point_mm, field="wall ray origin")
    ray_direction = _vector3(
        direction,
        field="wall ray direction",
        normalize=True,
    )
    maximum = _exact_finite_float(
        max_distance_mm,
        error="wall ray maximum distance must be positive and finite",
    )
    if maximum <= 0.0:
        raise StepMeasurementError("wall ray maximum distance must be positive and finite")
    minimum = -_GEOMETRIC_TOLERANCE_MM * 10.0

    intersector = IntCurvesFace_ShapeIntersector()
    intersector.Load(solid.wrapped, _GEOMETRIC_TOLERANCE_MM)
    line = gp_Lin(gp_Pnt(*origin), gp_Dir(*ray_direction))
    intersector.Perform(line, minimum, maximum)
    intersection_count = intersector.NbPnt()
    if (
        type(intersection_count) is not int
        or intersection_count < 0
        or intersection_count > MAX_WALL_INTERSECTIONS
    ):
        raise StepMeasurementError("wall ray returned an invalid intersection count")

    points: list[tuple[float, list[float]]] = []
    for index in range(1, intersection_count + 1):
        raw_distance = intersector.WParameter(index)
        distance = _exact_finite_float(
            raw_distance,
            error=f"wall ray intersection {index} has an invalid line parameter",
        )
        point = intersector.Pnt(index)
        coordinate = [
            _finite_number(component, field=f"wall ray intersection {index}[{axis}]")
            for axis, component in enumerate((point.X(), point.Y(), point.Z()))
        ]
        interval_tolerance = max(
            _GEOMETRIC_TOLERANCE_MM,
            max(abs(minimum), abs(maximum), 1.0) * 1e-12,
        )
        if (
            distance < minimum - interval_tolerance
            or distance > maximum + interval_tolerance
        ):
            raise StepMeasurementError(
                f"wall ray intersection {index} lies outside the requested interval"
            )
        expected_coordinate = [
            origin[axis] + ray_direction[axis] * distance for axis in range(3)
        ]
        coordinate_tolerance = max(
            _GEOMETRIC_TOLERANCE_MM * 10.0,
            max(
                1.0,
                abs(distance),
                *(abs(value) for value in origin),
                *(abs(value) for value in coordinate),
            )
            * 1e-12,
        )
        if any(
            not math.isclose(
                coordinate[axis],
                expected_coordinate[axis],
                rel_tol=0.0,
                abs_tol=coordinate_tolerance,
            )
            for axis in range(3)
        ):
            raise StepMeasurementError(
                f"wall ray intersection {index} is inconsistent with its line parameter"
            )
        points.append((distance, coordinate))
    points.sort(key=lambda item: item[0])
    deduplicated: list[tuple[float, list[float]]] = []
    for item in points:
        if not deduplicated or not math.isclose(
            item[0], deduplicated[-1][0], rel_tol=0.0, abs_tol=1e-6
        ):
            deduplicated.append(item)
    return deduplicated


def _inward_direction(
    solid: Any, point_mm: Sequence[float], normal: Sequence[float]
) -> list[float] | None:
    import cadquery as cq

    epsilon = 1e-5
    forward = [
        point_mm[index] + normal[index] * epsilon for index in range(3)
    ]
    backward = [
        point_mm[index] - normal[index] * epsilon for index in range(3)
    ]
    try:
        forward_inside = solid.isInside(cq.Vector(*forward))
        backward_inside = solid.isInside(cq.Vector(*backward))
    except Exception:
        return None
    if type(forward_inside) is not bool or type(backward_inside) is not bool:
        return None
    if forward_inside and not backward_inside:
        return list(normal)
    if backward_inside and not forward_inside:
        return [-component for component in normal]
    return None


def _measure_wall_probe(
    solid: Any,
    *,
    identifier: str,
    point_mm: Sequence[float],
    normal: Sequence[float],
    max_distance_mm: float,
    source: str,
) -> dict[str, Any]:
    inward = _inward_direction(solid, point_mm, normal)
    if inward is None:
        return {
            "error": "probe point is not on an unambiguous solid boundary",
            "id": identifier,
            "normal": list(normal),
            "point_mm": list(point_mm),
            "source": source,
            "status": "not_evaluable",
        }
    intersections = _wall_intersections(
        solid,
        point_mm=point_mm,
        direction=inward,
        max_distance_mm=max_distance_mm,
    )
    if not intersections:
        return {
            "error": "probe ray did not intersect the verified solid",
            "id": identifier,
            "normal": inward,
            "point_mm": list(point_mm),
            "source": source,
            "status": "not_evaluable",
        }

    near_zero = abs(intersections[0][0]) <= 1e-5
    if not near_zero or len(intersections) < 2:
        return {
            "error": "probe must start on a boundary and cross one wall",
            "id": identifier,
            "normal": inward,
            "point_mm": list(point_mm),
            "source": source,
            "status": "not_evaluable",
        }
    start_distance, start_point = intersections[0]
    end_distance, end_point = intersections[1]
    thickness = end_distance - start_distance
    if not math.isfinite(thickness) or thickness <= _GEOMETRIC_TOLERANCE_MM:
        return {
            "error": "probe ray did not resolve a positive wall thickness",
            "id": identifier,
            "normal": inward,
            "point_mm": list(point_mm),
            "source": source,
            "status": "not_evaluable",
        }
    return {
        "end_mm": end_point,
        "id": identifier,
        "normal": inward,
        "point_mm": start_point,
        "source": source,
        "status": "measured",
        "thickness_mm": thickness,
    }


def _validated_wall_probe(probe: Mapping[str, Any], *, index: int) -> dict[str, Any]:
    allowed = {
        "coverage_fraction",
        "critical_zone_id",
        "id",
        "max_distance_mm",
        "normal",
        "point_mm",
        "required_coverage_fraction",
        "sample_spacing_mm",
    }
    if set(probe) - allowed or not {"normal", "point_mm"} <= set(probe):
        raise StepMeasurementError(f"wall probe {index} has an invalid shape")
    identifier = probe.get("id", f"wall-probe-{index:04d}")
    if not isinstance(identifier, str) or not identifier:
        raise StepMeasurementError(f"wall probe {index} id must be non-empty")
    maximum = probe.get("max_distance_mm", MAX_ABS_COORDINATE_MM)
    maximum_value = _finite_number(maximum, field=f"wall_probes[{index}].max_distance_mm")
    if maximum_value <= 0.0:
        raise StepMeasurementError("wall probe max_distance_mm must be positive")
    critical_zone_id = probe.get("critical_zone_id")
    if critical_zone_id is not None and (
        type(critical_zone_id) is not str or not critical_zone_id.strip()
    ):
        raise StepMeasurementError(
            f"wall probe {index} critical_zone_id must be non-empty"
        )
    sample_spacing = probe.get("sample_spacing_mm")
    if sample_spacing is not None:
        sample_spacing = _length_number(
            sample_spacing,
            field=f"wall_probes[{index}].sample_spacing_mm",
        )
        if sample_spacing <= 0.0:
            raise StepMeasurementError("wall probe sample_spacing_mm must be positive")
    coverage_fraction = probe.get("coverage_fraction")
    if coverage_fraction is not None:
        coverage_fraction = _finite_number(
            coverage_fraction,
            field=f"wall_probes[{index}].coverage_fraction",
        )
        if not 0.0 <= coverage_fraction <= 1.0:
            raise StepMeasurementError("wall probe coverage_fraction must be 0..1")
    required_coverage_fraction = probe.get("required_coverage_fraction", 1.0)
    required_coverage_fraction = _finite_number(
        required_coverage_fraction,
        field=f"wall_probes[{index}].required_coverage_fraction",
    )
    if not 0.0 < required_coverage_fraction <= 1.0:
        raise StepMeasurementError(
            "wall probe required_coverage_fraction must be greater than 0 and at most 1"
        )
    return {
        "coverage_fraction": coverage_fraction,
        "critical_zone_id": critical_zone_id,
        "id": identifier,
        "max_distance_mm": maximum_value,
        "normal": _vector3(
            probe["normal"], field=f"wall_probes[{index}].normal", normalize=True
        ),
        "point_mm": _vector3(
            probe["point_mm"], field=f"wall_probes[{index}].point_mm"
        ),
        "required_coverage_fraction": required_coverage_fraction,
        "sample_spacing_mm": sample_spacing,
    }


def _cylindrical_face_probe(
    face: Any,
) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    """A point on a lateral cylindrical surface, and its radial direction.

    `Face.Center()` of a full cylindrical face lies on the AXIS, not on the surface,
    so `normalAt` raises there and the probe has no start. `positionAt` is no help
    either: measured, its v parameter is unnormalised on these faces and returns
    points off the end of the solid.

    The face's own two circular edges carry everything needed. Their centres define
    the axis, a point on either circle is on the surface, and sliding it half the
    axial length lands mid-face, away from the end edges where an inward direction is
    ambiguous.

    Returns None for any cylindrical face that is not a full lateral surface with two
    circular edges -- a fillet, a partial revolve, a swept blend. Those are left to
    the planar probes rather than guessed at.
    """

    edges = face.Edges()
    if type(edges) is not list:
        return None
    circles = [edge for edge in edges if edge.geomType() == "CIRCLE"]
    if len(circles) != 2:
        return None
    first_centre = circles[0].Center()
    axis = circles[1].Center().sub(first_centre)
    axial_length = axis.Length
    if not math.isfinite(axial_length) or axial_length <= _GEOMETRIC_TOLERANCE_MM:
        return None
    axis = axis.multiply(1.0 / axial_length)
    half = axis.multiply(axial_length / 2.0)
    surface_point = circles[0].startPoint().add(half)
    radial = surface_point.sub(first_centre.add(half))
    radius = radial.Length
    if not math.isfinite(radius) or radius <= _GEOMETRIC_TOLERANCE_MM:
        return None
    radial = radial.multiply(1.0 / radius)
    return (
        _point_tuple(surface_point, field="cylindrical face probe point"),
        _vector3(radial.toTuple(), field="cylindrical face probe normal", normalize=True),
    )


def _automatic_wall_probes(solid: Any) -> list[dict[str, Any]]:
    import cadquery as cq

    box = measure_bounding_box(solid)
    diagonal = math.sqrt(
        box["x_size"] ** 2 + box["y_size"] ** 2 + box["z_size"] ** 2
    )
    probes: list[dict[str, Any]] = []
    faces = solid.Faces()
    if type(faces) is not list:
        raise StepMeasurementError(
            "automatic wall measurement returned an invalid face collection"
        )
    if any(type(face) is not cq.Face for face in faces):
        raise StepMeasurementError(
            "automatic wall measurement returned an invalid face wrapper"
        )
    for face_index, face in enumerate(faces[:MAX_AUTOMATIC_WALL_PROBES]):
        try:
            geometry_type = face.geomType()
            if type(geometry_type) is not str:
                raise StepMeasurementError(
                    f"faces[{face_index}].geometry_type must be an exact string"
                )
            if geometry_type == "CYLINDER":
                # A ROUND PART'S THINNEST PATH IS ACROSS IT, AND ONLY THIS FACE SEES IT.
                #
                # Only planes were probed, so a solid rod offered nothing but its two
                # end planes and every probe ran its LENGTH. Measured 2026-08-06: 15 of
                # 82 finished V8 parts -- bolts, fasteners, pins -- were refused
                # publication for this and nothing else, because a 10 x 10 x 50 fastener
                # reported 50 mm against a smallest extent of 10 mm and
                # `measure_wall_thickness_summary` correctly failed it closed as
                # `incomplete_thickness_exceeded_envelope`.
                #
                # That fail-closed rule is untouched. This supplies the measurement it
                # was starving for: a radial probe from the lateral surface gives the
                # DIAMETER of a rod and the WALL of a tube, which is what a minimum wall
                # means for each. Verified on both -- 25 mm across a 25 x 180 rod, and
                # 3 mm on a 98 OD / 92 ID liner rather than its 98 mm diameter, because
                # the probe stops at the bore.
                radial = _cylindrical_face_probe(face)
                if radial is None:
                    continue
                surface_point, radial_normal = radial
                measured = _measure_wall_probe(
                    solid,
                    identifier=f"face-radial-{face_index:04d}",
                    point_mm=surface_point,
                    normal=radial_normal,
                    max_distance_mm=max(diagonal * 2.0, 1.0),
                    source="automatic_face_normal",
                )
                probes.append(measured)
                continue
            if geometry_type != "PLANE":
                continue
            center_vector = face.Center()
            if type(center_vector) is not cq.Vector:
                raise StepMeasurementError(
                    f"faces[{face_index}].center must be an exact CadQuery vector"
                )
            center = _point_tuple(center_vector, field=f"faces[{face_index}].center")
            normal_vector = face.normalAt(center_vector)
            if type(normal_vector) is not cq.Vector:
                raise StepMeasurementError(
                    f"faces[{face_index}].normal must be an exact CadQuery vector"
                )
            normal = _vector3(
                normal_vector.toTuple(),
                field=f"faces[{face_index}].normal",
                normalize=True,
            )
            measured = _measure_wall_probe(
                solid,
                identifier=f"face-normal-{face_index:04d}",
                point_mm=center,
                normal=normal,
                max_distance_mm=max(diagonal * 2.0, 1.0),
                source="automatic_face_normal",
            )
        except Exception as exc:
            measured = {
                "error": _bounded_error(exc),
                "id": f"face-normal-{face_index:04d}",
                "normal": None,
                "point_mm": None,
                "source": "automatic_face_normal",
                "status": "not_evaluable",
            }
        probes.append(measured)
    return probes


def measure_wall_thickness_probes(
    solid: Any,
    probes: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Project explicit or automatic probes along inward face normals."""

    if not isinstance(probes, (list, tuple)) or not all(
        isinstance(probe, Mapping) for probe in probes
    ):
        raise StepMeasurementError("wall probes must be a sequence of objects")
    if len(probes) > MAX_AUTOMATIC_WALL_PROBES:
        raise StepMeasurementError("wall probe count exceeds its limit")
    if not probes:
        return _automatic_wall_probes(solid)
    identifiers: set[str] = set()
    results = []
    for index, raw_probe in enumerate(probes):
        probe = _validated_wall_probe(raw_probe, index=index)
        if probe["id"] in identifiers:
            raise StepMeasurementError("wall probe IDs must be unique")
        identifiers.add(probe["id"])
        measured = _measure_wall_probe(
                solid,
                identifier=probe["id"],
                point_mm=probe["point_mm"],
                normal=probe["normal"],
                max_distance_mm=probe["max_distance_mm"],
                source="run_config",
            )
        measured.update(
            {
                "critical_zone_id": probe["critical_zone_id"],
                "coverage_fraction": probe["coverage_fraction"],
                "required_coverage_fraction": probe["required_coverage_fraction"],
                "sample_spacing_mm": probe["sample_spacing_mm"],
                "measurement_method": "exact BREP line/face intersections",
                "measurement_method_version": MEASUREMENT_METHOD_VERSION,
                "uncertainty_mm": _GEOMETRIC_TOLERANCE_MM,
            }
        )
        results.append(measured)
    return results


def _is_exact_right_circular_cylinder(solid: Any, faces: Sequence[Any]) -> bool:
    """Return whether this solid IS a right circular cylinder, by volume identity.

    Completeness here rests on the same kind of argument as the box case above, not
    on a weaker one. A right circular cylinder has one through-material distance on
    its lateral surface -- the diameter, identical at every point -- and one along its
    axis. There is no taper and no edge that can be thinner, so probing the lateral
    face once and each end once yields the global minimum.

    That argument holds only if the solid really is the cylinder its faces suggest, so
    the test is the volume identity: pi * r^2 * h, to the geometric tolerance. Anything
    cut, bored, flatted or filleted fails it and falls through to the existing
    fail-closed path.

    Measured 2026-08-06: 15 of 82 finished V8 parts were refused publication solely
    because no wall could be measured on shapes of exactly this kind -- bolts,
    fasteners and pins.
    """

    import cadquery as cq

    if type(faces) is not list or len(faces) != 3:
        return False
    if any(type(face) is not cq.Face for face in faces):
        return False
    try:
        lateral = [face for face in faces if face.geomType() == "CYLINDER"]
        ends = [face for face in faces if face.geomType() == "PLANE"]
        if len(lateral) != 1 or len(ends) != 2:
            return False
        probe = _cylindrical_face_probe(lateral[0])
        if probe is None:
            return False
        circles = [edge for edge in lateral[0].Edges() if edge.geomType() == "CIRCLE"]
        if len(circles) != 2:
            return False
        first_centre = circles[0].Center()
        height = circles[1].Center().sub(first_centre).Length
        radius = circles[0].startPoint().sub(first_centre).Length
        if not math.isfinite(height) or not math.isfinite(radius):
            return False
        if height <= _GEOMETRIC_TOLERANCE_MM or radius <= _GEOMETRIC_TOLERANCE_MM:
            return False
        expected_volume = math.pi * radius * radius * height
        measured_volume = float(solid.Volume())
        if not math.isfinite(measured_volume) or expected_volume <= 0.0:
            return False
        # Relative, because a 500 mm part carries more absolute kernel noise than a
        # 5 mm one, and an absolute tolerance would either reject large correct parts
        # or admit small cut ones.
        #
        # HONEST NOTE ON WHAT IS ACTUALLY DOING THE WORK HERE. Mutating this line to
        # `return True` fails NO test: every counterexample that could be built --
        # cross-drilled, flatted, bored, end-drilled, obliquely cut -- is already
        # rejected above, because removing material from a cylinder always adds a
        # face or destroys a circular edge. The identity is therefore UNEXERCISED
        # defence in depth, not a verified guard.
        #
        # It stays anyway. These solids arrive as model-authored STEP, and the cost
        # of being wrong is asymmetric: admitting a shape that is not a cylinder
        # publishes a wall that is not the minimum, which is the incident the
        # fail-closed rule downstream was written for.
        return abs(measured_volume - expected_volume) / expected_volume <= 1e-6
    except Exception:
        return False


def _has_complete_automatic_wall_scope(solid: Any, faces: Sequence[Any]) -> bool:
    """Return whether face-center probes prove the global box minimum.

    Sampling every planar face center is not complete evidence for a general
    polyhedron: a taper can be thinnest at an edge while every center probe
    reports a larger value.  Restrict automatic completeness to a six-face,
    axis-aligned rectangular solid whose planes occupy each bounding-box
    extreme and whose volume fills that envelope.  Explicit configured probes
    remain available for all other geometry.
    """

    import cadquery as cq

    if type(faces) is not list or len(faces) != 6:
        return False
    if any(type(face) is not cq.Face for face in faces):
        return False
    try:
        for face in faces:
            geometry_type = face.geomType()
            if type(geometry_type) is not str or geometry_type != "PLANE":
                return False
        box = measure_bounding_box(solid)
        diagonal = math.sqrt(
            box["x_size"] ** 2 + box["y_size"] ** 2 + box["z_size"] ** 2
        )
        normal_scale = max(diagonal, 1.0)
        plane_tolerance = max(
            _GEOMETRIC_TOLERANCE_MM * 4.0,
            diagonal * 1e-12,
        )
        axis_names = ("x", "y", "z")
        occupied_extremes: dict[int, set[str]] = {
            axis: set() for axis in range(3)
        }
        axis_counts = [0, 0, 0]
        for face_index, face in enumerate(faces):
            center_vector = face.Center()
            center = _point_tuple(
                center_vector,
                field=f"faces[{face_index}].center",
            )
            normal = _vector3(
                face.normalAt(center_vector).toTuple(),
                field=f"faces[{face_index}].normal",
                normalize=True,
            )
            dominant_axis = max(range(3), key=lambda axis: abs(normal[axis]))
            if any(
                abs(normal[axis]) * normal_scale > _GEOMETRIC_TOLERANCE_MM
                for axis in range(3)
                if axis != dominant_axis
            ):
                return False
            axis_name = axis_names[dominant_axis]
            coordinate = center[dominant_axis]
            if math.isclose(
                coordinate,
                box[f"{axis_name}_min"],
                rel_tol=0.0,
                abs_tol=plane_tolerance,
            ):
                occupied_extremes[dominant_axis].add("min")
            elif math.isclose(
                coordinate,
                box[f"{axis_name}_max"],
                rel_tol=0.0,
                abs_tol=plane_tolerance,
            ):
                occupied_extremes[dominant_axis].add("max")
            else:
                return False
            axis_counts[dominant_axis] += 1
        if axis_counts != [2, 2, 2] or any(
            extremes != {"min", "max"}
            for extremes in occupied_extremes.values()
        ):
            return False
        envelope_volume = box["x_size"] * box["y_size"] * box["z_size"]
        return math.isclose(
            measure_volume(solid),
            envelope_volume,
            rel_tol=1e-12,
            abs_tol=_MIN_VOLUME_MM3,
        )
    except Exception:
        return False


def _prismatic_face_descriptor(
    face: Any,
    *,
    face_index: int,
) -> dict[str, Any] | None:
    """Describe one surface in the bounded analytic Z-prismatic class.

    The accepted class contains only axis-aligned planes and cylindrical
    surfaces whose axes are parallel to Z.  Full cylinders cover drilled
    bores and bosses; trimmed cylindrical patches cover vertical corner
    fillets.  Cones, spheres, tori, splines, tapers, and oblique planes remain
    deliberately outside the class.
    """

    import cadquery as cq

    if type(face) is not cq.Face:
        return None
    geometry_type = face.geomType()
    if type(geometry_type) is not str:
        return None
    try:
        bounds = face.BoundingBox()
        z_min = _finite_number(
            bounds.zmin,
            field=f"faces[{face_index}].bounds.z_min",
        )
        z_max = _finite_number(
            bounds.zmax,
            field=f"faces[{face_index}].bounds.z_max",
        )
        center_vector = face.Center()
        if type(center_vector) is not cq.Vector:
            return None
        center = _point_tuple(
            center_vector,
            field=f"faces[{face_index}].center",
        )
        if geometry_type == "PLANE":
            normal_vector = face.normalAt(center_vector)
            if type(normal_vector) is not cq.Vector:
                return None
            normal = _vector3(
                normal_vector.toTuple(),
                field=f"faces[{face_index}].normal",
                normalize=True,
            )
            dominant_axis = max(range(3), key=lambda axis: abs(normal[axis]))
            axis_aligned = abs(normal[dominant_axis]) >= 1.0 - 1e-9 and not any(
                abs(normal[axis]) > 1e-9
                for axis in range(3)
                if axis != dominant_axis
            )
            # A VERTICAL PLANE AT ANY AZIMUTH IS STILL A SIDE FACE.
            #
            # `axis` is an INDEX, so a face only had one when its normal was exactly a
            # coordinate direction. A hexagon has six vertical flats and only two are:
            # the rest sit at plus or minus sixty degrees and were returned as None, so
            # one unclassifiable face made the whole pair path refuse the part. Measured
            # 2026-08-06: every connecting-rod cap fastener in the V8 carried no wall.
            #
            # The completeness argument does not mention axes -- this file says so where
            # X and Y were added, "the restriction lives in the classifier, not in the
            # proof" -- and azimuth is that same case.
            #
            # TILT IS STILL REFUSED. A plane whose normal leaves the plane perpendicular
            # to Z can be thinnest at an edge no face-centre pair samples, which is why
            # the class is bounded at all. Azimuth-free is not orientation-free.
            vertical = abs(normal[2]) <= 1e-9
            if not axis_aligned and not vertical:
                return None
            return {
                "axis": dominant_axis if axis_aligned else None,
                "center_mm": center,
                "coordinate_mm": center[dominant_axis],
                # Signed distance from the origin along this plane's OWN normal, which
                # is the only offset that means anything once azimuth is free.
                "offset_mm": sum(center[index] * normal[index] for index in range(3)),
                "kind": "plane",
                "normal": normal,
                "vertical": vertical,
                "z_max": z_max,
                "z_min": z_min,
            }
        if geometry_type == "CYLINDER":
            cylinder = _cylinder_feature(face, face_index=face_index)
            if cylinder is None:
                return None
            axis = _canonical_axis(cylinder["axis"])
            if abs(axis[2]) < 1.0 - 1e-9 or any(
                abs(axis[index]) > 1e-9 for index in (0, 1)
            ):
                return None
            return {
                "axis_center_mm": cylinder["center_mm"],
                "circumference_complete": cylinder[
                    "circumferential_coverage_complete"
                ],
                "kind": "cylinder",
                "radius_mm": float(cylinder["diameter_mm"]) / 2.0,
                # Every cylinder this class admits has its axis parallel to Z, checked
                # just above, so it is a side face by construction. Stated rather than
                # re-derived at each reader, which is how the old `axis != 2` test came
                # to be spelled two different ways for the two kinds.
                "vertical": True,
                "z_max": z_max,
                "z_min": z_min,
            }
    except Exception:
        return None
    return None


def _prismatic_surface_samples(face: Any) -> list[list[float]]:
    """Return bounded interior surface samples without crossing trim holes."""

    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_IN
    from OCP.gp import gp_Pnt2d

    raw_bounds = BRepTools.UVBounds_s(face.wrapped)
    if type(raw_bounds) not in {list, tuple} or len(raw_bounds) != 4:
        raise StepMeasurementError("prismatic face has invalid parameter bounds")
    u_min, u_max, v_min, v_max = [
        _exact_finite_float(
            value,
            error="prismatic face has non-finite parameter bounds",
        )
        for value in raw_bounds
    ]
    if (
        u_max - u_min <= _GEOMETRIC_TOLERANCE_MM
        or v_max - v_min <= _GEOMETRIC_TOLERANCE_MM
    ):
        raise StepMeasurementError("prismatic face has degenerate parameter bounds")
    adaptor = BRepAdaptor_Surface(face.wrapped)
    classifier = BRepClass_FaceClassifier()
    samples: list[list[float]] = []
    count = PRISMATIC_FACE_SAMPLES_PER_AXIS
    for u_index in range(count):
        u = u_min + (u_index + 0.5) * (u_max - u_min) / count
        for v_index in range(count):
            v = v_min + (v_index + 0.5) * (v_max - v_min) / count
            classifier.Perform(
                face.wrapped,
                gp_Pnt2d(u, v),
                _GEOMETRIC_TOLERANCE_MM,
            )
            if classifier.State() != TopAbs_IN:
                continue
            point = adaptor.Value(u, v)
            samples.append(
                _vector3(
                    [point.X(), point.Y(), point.Z()],
                    field="prismatic face sample",
                )
            )
    return samples


def _point_is_on_face(face: Any, point_mm: Sequence[float]) -> bool:
    import cadquery as cq

    try:
        distance = face.distance(cq.Vertex.makeVertex(*point_mm))
    except Exception:
        return False
    return type(distance) in {int, float} and math.isfinite(distance) and distance <= 1e-6


def _prismatic_boundaries_are_opposed(
    left_face: Any,
    right_face: Any,
    left_point: Sequence[float],
    right_point: Sequence[float],
) -> bool | None:
    """Classify whether one exact closest segment is wall-normal on both faces."""

    import cadquery as cq

    try:
        left = _vector3(left_point, field="prismatic opposed left point")
        right = _vector3(right_point, field="prismatic opposed right point")
        delta = [right[index] - left[index] for index in range(3)]
        distance = math.sqrt(sum(component * component for component in delta))
        if distance <= _GEOMETRIC_TOLERANCE_MM:
            return False
        direction = [component / distance for component in delta]
        normals: list[list[float]] = []
        for face, point, field in (
            (left_face, left, "left"),
            (right_face, right, "right"),
        ):
            normal_vector = face.normalAt(cq.Vector(*point))
            if type(normal_vector) is not cq.Vector:
                return None
            normals.append(
                _vector3(
                    normal_vector.toTuple(),
                    field=f"prismatic opposed {field} normal",
                    normalize=True,
                )
            )
    except Exception:
        return None
    left_normal, right_normal = normals
    tolerance = _GEOMETRIC_TOLERANCE_MM
    return (
        sum(
            left_component * right_component
            for left_component, right_component in zip(
                left_normal, right_normal, strict=True
            )
        )
        <= -1.0 + tolerance
        and abs(
            sum(
                component * axis
                for component, axis in zip(
                    left_normal, direction, strict=True
                )
            )
        )
        >= 1.0 - tolerance
        and abs(
            sum(
                component * axis
                for component, axis in zip(
                    right_normal, direction, strict=True
                )
            )
        )
        >= 1.0 - tolerance
    )


def _prismatic_boundary_probe(
    solid: Any,
    left_face: Any,
    right_face: Any,
    *,
    identifier: str,
    left_point: Sequence[float],
    right_point: Sequence[float],
) -> dict[str, Any] | None:
    """Prove one boundary-to-boundary segment is exactly one material wall."""

    left = _vector3(left_point, field=f"{identifier}.left_point")
    right = _vector3(right_point, field=f"{identifier}.right_point")
    delta = [right[index] - left[index] for index in range(3)]
    distance = math.sqrt(sum(component * component for component in delta))
    if not math.isfinite(distance) or distance <= _GEOMETRIC_TOLERANCE_MM:
        return None
    if not _point_is_on_face(left_face, left) or not _point_is_on_face(
        right_face, right
    ):
        return None
    direction = [component / distance for component in delta]
    tolerance = max(1e-6, distance * 1e-10)
    for start, end, normal in (
        (left, right, direction),
        (right, left, [-component for component in direction]),
    ):
        measured = _measure_wall_probe(
            solid,
            identifier=identifier,
            point_mm=start,
            normal=normal,
            max_distance_mm=distance + tolerance * 10.0,
            source="automatic_brep_boundary_pair",
        )
        if measured["status"] != "measured":
            continue
        if not math.isclose(
            measured["thickness_mm"],
            distance,
            rel_tol=0.0,
            abs_tol=tolerance,
        ) or any(
            not math.isclose(
                actual,
                expected,
                rel_tol=0.0,
                abs_tol=tolerance,
            )
            for actual, expected in zip(measured["end_mm"], end, strict=True)
        ):
            continue
        return measured
    return None


def _parallel_plane_pair_probes(
    solid: Any,
    left_face: Any,
    right_face: Any,
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    *,
    identifier: str,
) -> list[dict[str, Any]]:
    if left["kind"] != "plane" or right["kind"] != "plane":
        return []
    # Opposed when the normals are anti-parallel, which is true of a hexagon's flats at
    # sixty degrees exactly as it is of a box's at ninety. Comparing `axis` indices could
    # only ever see the second case.
    left_normal = [float(v) for v in left["normal"]]
    right_normal = [float(v) for v in right["normal"]]
    if sum(left_normal[i] * right_normal[i] for i in range(3)) > -1.0 + 1e-9:
        return []
    records: list[dict[str, Any]] = []
    for source_face, target_face, source, target in (
        (left_face, right_face, left, right),
        (right_face, left_face, right, left),
    ):
        # Measure along the SOURCE face's own normal so the sample lands on the target
        # plane rather than on a coordinate plane through it. For an axis-aligned pair
        # this is the assignment it replaces.
        direction = [float(v) for v in source["normal"]]
        target_offset = sum(
            float(target["center_mm"][i]) * direction[i] for i in range(3)
        )
        for sample_index, source_point in enumerate(
            _prismatic_surface_samples(source_face)
        ):
            travelled = target_offset - sum(
                float(source_point[i]) * direction[i] for i in range(3)
            )
            target_point = [
                float(source_point[i]) + direction[i] * travelled for i in range(3)
            ]
            record = _prismatic_boundary_probe(
                solid,
                source_face,
                target_face,
                identifier=f"{identifier}-plane-{sample_index:03d}",
                left_point=source_point,
                right_point=target_point,
            )
            if record is not None:
                records.append(record)
                return records
    return records


def _coaxial_cylinder_pair_probes(
    solid: Any,
    left_face: Any,
    right_face: Any,
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    *,
    identifier: str,
) -> list[dict[str, Any]]:
    if left["kind"] != "cylinder" or right["kind"] != "cylinder":
        return []
    left_axis = left["axis_center_mm"]
    right_axis = right["axis_center_mm"]
    if math.hypot(
        float(left_axis[0]) - float(right_axis[0]),
        float(left_axis[1]) - float(right_axis[1]),
    ) > 1e-6:
        return []
    records: list[dict[str, Any]] = []
    for sample_index, point in enumerate(_prismatic_surface_samples(left_face)):
        radial_x = point[0] - float(left_axis[0])
        radial_y = point[1] - float(left_axis[1])
        radial_norm = math.hypot(radial_x, radial_y)
        if radial_norm <= _GEOMETRIC_TOLERANCE_MM:
            continue
        target = [
            float(right_axis[0])
            + radial_x / radial_norm * float(right["radius_mm"]),
            float(right_axis[1])
            + radial_y / radial_norm * float(right["radius_mm"]),
            point[2],
        ]
        record = _prismatic_boundary_probe(
            solid,
            left_face,
            right_face,
            identifier=f"{identifier}-cylinder-{sample_index:03d}",
            left_point=point,
            right_point=target,
        )
        if record is not None:
            records.append(record)
            return records
    return records


def _prismatic_pair_probe(
    solid: Any,
    left_face: Any,
    right_face: Any,
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    *,
    left_index: int,
    right_index: int,
) -> tuple[bool, list[dict[str, Any]], float | None]:
    """Evaluate one analytic pair and retain any unresolved positive lower bound."""

    from OCP.BRepExtrema import BRepExtrema_DistShapeShape

    identifier = f"brep-boundary-{left_index:04d}-{right_index:04d}"
    # OPPOSED ACROSS MATERIAL, NOT MERELY MEETING.
    #
    # Two SIDE faces whose axial extents only abut share a boundary, not a wall, and the
    # extrema between them runs along the step where they meet. Measured 2026-08-06 on a
    # real cap fastener -- a cylinder of radius 5.0 over z 0 to 8 and a hex flat of
    # apothem 3.681 over z 8 to 42 -- the extrema ran from (-2.5, 4.33, 8.0) to
    # (-2.125, 3.681, 8.0): both endpoints at z = 8.0 exactly, in-plane along the
    # shoulder, reporting 0.75 mm.
    #
    # That is the radial width of a step. It is SMALLER than any real wall the part has,
    # so the fail-closed envelope rule downstream would not have caught it, and it would
    # have published as the bolt's minimum wall. The first attempt at the azimuth change
    # was reverted for exactly this.
    #
    # Applied only when BOTH faces are side faces. Two end caps have degenerate axial
    # extents that never overlap -- a plate's top and bottom are z_min == z_max at
    # different heights -- and they are the axial pair that measures its thickness.
    # TWO PLANES ARE A WALL ONLY WHEN THEY FACE EACH OTHER.
    #
    # The extrema path measures any two classified faces, which was harmless while only
    # axis-aligned planes classified: a box's faces are either opposed or perpendicular,
    # and a perpendicular pair meets at an edge and contributes nothing. A hexagon breaks
    # that. Its flats sit at sixty-degree steps, so two of them can be neither opposed nor
    # touching, and the extrema between a pair two steps apart is the chord across the
    # corner between them -- measured 4.25 mm on the real cap fastener, which is exactly
    # the hex circumradius and not a wall.
    #
    # A hexagonal prism's thinnest section is across the flats, 7.362 mm here. Requiring
    # anti-parallel normals keeps that pair and drops the corner chords.
    if left["kind"] == "plane" and right["kind"] == "plane":
        alignment = sum(
            float(left["normal"][index]) * float(right["normal"][index])
            for index in range(3)
        )
        if alignment > -1.0 + 1e-9:
            return True, [], None
    both_side_faces = bool(left.get("vertical")) and bool(right.get("vertical"))
    if both_side_faces:
        shared_extent = min(float(left["z_max"]), float(right["z_max"])) - max(
            float(left["z_min"]), float(right["z_min"])
        )
        if shared_extent <= _GEOMETRIC_TOLERANCE_MM:
            # RESOLVED, CONTRIBUTING NOTHING -- the same shape the touching case below
            # returns. `False` here would mean "this solid could not be evaluated" and
            # abort the whole part, which is a different statement: these two faces are
            # simply not a pair, and every other pair is still measurable.
            return True, [], None
    try:
        extrema = BRepExtrema_DistShapeShape(
            left_face.wrapped,
            right_face.wrapped,
        )
        extrema.Perform()
        if not extrema.IsDone():
            return False, [], None
        minimum = _exact_finite_float(
            extrema.Value(),
            error="prismatic face-pair distance is invalid",
        )
        solution_count = extrema.NbSolution()
        if (
            type(solution_count) is not int
            or solution_count < 0
            or solution_count > MAX_PRISMATIC_PAIR_SOLUTIONS
        ):
            return False, [], None
        if minimum <= _GEOMETRIC_TOLERANCE_MM:
            return True, [], None

        records = _parallel_plane_pair_probes(
            solid,
            left_face,
            right_face,
            left,
            right,
            identifier=identifier,
        )
        records.extend(
            _coaxial_cylinder_pair_probes(
                solid,
                left_face,
                right_face,
                left,
                right,
                identifier=identifier,
            )
        )
        if records:
            return True, records, None

        vertical_left = bool(left.get("vertical"))
        vertical_right = bool(right.get("vertical"))
        common_z_min = max(float(left["z_min"]), float(right["z_min"]))
        common_z_max = min(float(left["z_max"]), float(right["z_max"]))
        normalize_z = (
            vertical_left
            and vertical_right
            and common_z_max - common_z_min > 1e-6
        )
        unresolved_opposed_pair = False
        for solution_index in range(1, solution_count + 1):
            left_point = list(extrema.PointOnShape1(solution_index).Coord())
            right_point = list(extrema.PointOnShape2(solution_index).Coord())
            if normalize_z:
                interior_z = (common_z_min + common_z_max) / 2.0
                left_point[2] = interior_z
                right_point[2] = interior_z
            opposed = _prismatic_boundaries_are_opposed(
                left_face,
                right_face,
                left_point,
                right_point,
            )
            if opposed is None:
                return False, [], None
            unresolved_opposed_pair = unresolved_opposed_pair or opposed
            record = _prismatic_boundary_probe(
                solid,
                left_face,
                right_face,
                identifier=f"{identifier}-solution-{solution_index:03d}",
                left_point=left_point,
                right_point=right_point,
            )
            if record is not None:
                return True, [record], None
        if solution_count == 0:
            return False, [], None
        return True, [], minimum if unresolved_opposed_pair else None
    except Exception:
        return False, [], None


def _complete_prismatic_boundary_pair_probes(
    solid: Any,
    faces: Sequence[Any],
) -> list[dict[str, Any]] | None:
    """Measure the global minimum for a bounded analytic Z-prismatic solid.

    Completeness comes from classifying every boundary face and evaluating
    every unordered pair.  A reported candidate must also survive the exact
    line/face intersection proof in ``_measure_wall_probe``; declarations and
    caller-supplied sampling never upgrade this scope.
    """

    if (
        type(faces) is not list
        or not 1 <= len(faces) <= MAX_PRISMATIC_WALL_FACES
    ):
        return None
    descriptors = [
        _prismatic_face_descriptor(face, face_index=index)
        for index, face in enumerate(faces)
    ]
    if any(descriptor is None for descriptor in descriptors):
        return None

    records: list[dict[str, Any]] = []
    unresolved_lower_bounds: list[float] = []
    for left_index, left_face in enumerate(faces):
        left = descriptors[left_index]
        assert left is not None
        for right_index in range(left_index + 1, len(faces)):
            right = descriptors[right_index]
            assert right is not None
            complete, pair_records, unresolved_lower_bound = _prismatic_pair_probe(
                solid,
                left_face,
                faces[right_index],
                left,
                right,
                left_index=left_index,
                right_index=right_index,
            )
            if not complete:
                return None
            records.extend(pair_records)
            if unresolved_lower_bound is not None:
                unresolved_lower_bounds.append(unresolved_lower_bound)
    if not records:
        return None
    minimum_material_thickness = min(
        float(record["thickness_mm"]) for record in records
    )
    if any(
        lower_bound
        < minimum_material_thickness - _GEOMETRIC_TOLERANCE_MM
        for lower_bound in unresolved_lower_bounds
    ):
        return None
    return records


# Quarter turns that bring a coordinate axis onto Z, each with the inverse map that carries
# a measured point back into the part's own frame. Forward is applied to the SOLID by
# CadQuery; the inverse is applied to reported POINTS here, so the two must stay paired --
# `test_the_reported_coordinate_returns_to_the_parts_own_frame` pins exactly that.
#
#   about Y by +90:  (x, y, z) -> ( z, y, -x)      inverse: (x, y, z) -> (-z,  y,  x)
#   about X by -90:  (x, y, z) -> ( x, z, -y)      inverse: (x, y, z) -> ( x, -z,  y)
_AXIS_TO_Z_ROTATIONS: tuple[tuple[str, tuple[float, float, float], float, Any], ...] = (
    (
        "complete_axis_aligned_x_prismatic_boundary_pairs",
        (0.0, 1.0, 0.0),
        90.0,
        lambda point: [-point[2], point[1], point[0]],
    ),
    (
        "complete_axis_aligned_y_prismatic_boundary_pairs",
        (1.0, 0.0, 0.0),
        -90.0,
        lambda point: [point[0], -point[2], point[1]],
    ),
)


def _prismatic_pair_probes_off_axis(
    solid: Any,
    faces: Sequence[Any],
) -> tuple[list[dict[str, Any]], str] | None:
    """Measure a prismatic solid whose axis lies on X or Y, in the part's own frame.

    Returns the probe records with every reported point mapped back out of the rotated
    frame, plus the scope naming which axis carried the measurement, or None when no
    quarter turn admits the solid.
    """

    # ONLY A PART WITH AN OFF-Z CYLINDER CAN BE HELPED BY TURNING IT.
    #
    # `_prismatic_face_descriptor` already accepts an axis-aligned PLANE on any dominant
    # axis, so a solid made only of planes is admitted, or refused, identically in every
    # orientation and rotating it is pure waste. Measured 2026-08-05: without this guard a
    # prismatic part had its faces measured 4 times instead of 2, because each rotation
    # attempt re-ran the whole pair probe -- caught by
    # `test_wall_completeness_rejects_staged_face_alias_without_dispatch`, which counts the
    # dispatches precisely so that extra kernel work cannot creep in unnoticed.
    # Uses the faces the caller ALREADY fetched. Re-fetching them here would be a third
    # `Faces()` call on the original solid, and
    # `test_wall_completeness_rejects_staged_face_alias_without_dispatch` stages a poisoned
    # face on the second call precisely to prove no extra inspection creeps in.
    try:
        import cadquery as cq

        if not any(
            type(face) is cq.Face and face.geomType() == "CYLINDER" for face in faces
        ):
            return None
    except Exception:
        return None

    for scope, axis, angle, inverse in _AXIS_TO_Z_ROTATIONS:
        try:
            rotated = solid.rotate((0.0, 0.0, 0.0), axis, angle)
            faces = rotated.Faces()
            if type(faces) is not list:
                continue
            records = _complete_prismatic_boundary_pair_probes(rotated, faces)
        except Exception:
            continue
        if records is None:
            continue
        restored: list[dict[str, Any]] = []
        for record in records:
            point = record.get("point_mm")
            if isinstance(point, (list, tuple)) and len(point) == 3:
                restored.append({**record, "point_mm": inverse([float(v) for v in point])})
            else:
                restored.append(dict(record))
        return restored, scope
    return None


def measure_wall_thickness_summary(
    solid: Any,
    probes: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Return complete, fail-closed wall evidence for one solid and probe set."""

    wall_results = measure_wall_thickness_probes(solid, probes)
    faces = solid.Faces()
    if type(faces) is not list:
        raise StepMeasurementError(
            "wall summary returned an invalid face collection"
        )
    if probes:
        wall_evidence_complete = bool(wall_results) and all(
            result["status"] == "measured"
            and result.get("critical_zone_id") is not None
            and result.get("sample_spacing_mm") is not None
            and result.get("coverage_fraction") is not None
            and result["coverage_fraction"]
            >= result["required_coverage_fraction"]
            for result in wall_results
        )
        wall_scope = (
            "configured_critical_zones"
            if wall_evidence_complete
            else "incomplete_configured_sampling"
        )
    else:
        complete_automatic_scope = _has_complete_automatic_wall_scope(solid, faces)
        exact_cylinder = not complete_automatic_scope and (
            _is_exact_right_circular_cylinder(solid, faces)
        )
        if complete_automatic_scope or exact_cylinder:
            wall_scope = (
                _WALL_SCOPE_EXACT_RIGHT_CIRCULAR_CYLINDER
                if exact_cylinder
                else "complete_axis_aligned_box_face_centers"
            )
            wall_evidence_complete = (
                len(wall_results) == len(faces)
                and all(result["status"] == "measured" for result in wall_results)
            )
        else:
            boundary_pair_results = _complete_prismatic_boundary_pair_probes(
                solid,
                faces,
            )
            if boundary_pair_results is not None:
                wall_results = boundary_pair_results
                wall_scope = "complete_axis_aligned_z_prismatic_boundary_pairs"
                wall_evidence_complete = True
            else:
                # THE SAME PART LYING ON X OR Y HAS THE SAME WALL.
                #
                # `_prismatic_face_descriptor` accepts an axis-aligned PLANE on any dominant
                # axis and a CYLINDER only when its axis is parallel to Z. The completeness
                # argument above never mentions Z -- it comes from classifying every boundary
                # face and evaluating every unordered pair -- so the restriction lives in the
                # classifier, not in the proof.
                #
                # A measurement that depends on how the part happens to sit in the assembly
                # frame is not a measurement. Measured 2026-08-05 on the retained STEP of each
                # of the 16 preliminary parts in bench-fleet-20260803: 0 of 16 admitted as
                # they lie, 14 of 16 admitted once the cylinder axis is brought to Z, and the
                # values matched geometry the kernel had already measured independently --
                # 11.0 mm against a 42 mm outer diameter over a 20 mm bore, and so on.
                #
                # Bringing the axis to Z and reusing the proven pair probe is deliberate: it
                # reuses the completeness argument verbatim rather than re-deriving it for a
                # second axis, which is the part that would be easy to get subtly wrong.
                #
                # The quarter turn is a signed coordinate swap up to floating-point trig. It
                # is NOT bit-exact: the error is about 1e-14 mm on a 180 mm part, seven orders
                # of magnitude below `_GEOMETRIC_TOLERANCE_MM`.
                #
                # A solid rod is still refused by the envelope guard below, which runs after
                # this and does not care which axis produced the number.
                rotated = _prismatic_pair_probes_off_axis(solid, faces)
                if rotated is not None:
                    wall_results, wall_scope = rotated
                    wall_evidence_complete = True
                else:
                    wall_scope = "incomplete_automatic_face_centers"
                    wall_evidence_complete = False
    measured_walls = [
        result for result in wall_results if result["status"] == "measured"
    ]
    minimum = (
        min(measured_walls, key=lambda result: result["thickness_mm"])
        if wall_evidence_complete and measured_walls
        else None
    )
    # A MATERIAL THICKNESS CAN NEVER EXCEED THE PART'S SMALLEST EXTENT.
    #
    # The smallest bounding-box extent is the width of the thinnest axis-aligned slab
    # containing the solid, so every through-material path along that axis is at most
    # that long, and a minimum taken over all directions is at most that again. This is
    # a geometric bound and needs no CAD to know.
    #
    # The Z-prismatic scope violates it on a solid rod. Completeness there is derived
    # from evaluating every unordered pair of DISTINCT boundary faces, and a solid
    # cylinder's lateral face has no opposing distinct face -- the material opposite it
    # is the same face, across the axis -- so the diameter is never a candidate pair and
    # only the two end planes are. Measured 2026-08-05, a cylinder of diameter 25 and
    # length 180 reported 180.0 mm with its evidence declared COMPLETE, and two artifacts
    # in bench-fleet-20260803 published that shape: pump/pump-shaft at 180.0 mm inside a
    # 25 x 25 x 180 envelope and turbine/turbine-shaft at 200.0 mm inside 40 x 40 x 200.
    #
    # This fails CLOSED rather than guessing a better number. Refusing is a first-class
    # success; publishing a wall thicker than the part is not, and the permissive
    # direction is the dangerous one because it accepts a part that should be refused.
    #
    # The comparison is strict. Equality is the common CORRECT case -- a plate, a cube, a
    # disc and an L-bracket all have a minimum wall exactly equal to their smallest
    # extent -- so a non-strict bound here would discard four correct measurements to
    # catch one wrong one.
    if minimum is not None:
        envelope = measure_bounding_box(solid)
        smallest_extent = min(
            envelope["x_size"], envelope["y_size"], envelope["z_size"]
        )
        if float(minimum["thickness_mm"]) > smallest_extent + _GEOMETRIC_TOLERANCE_MM:
            wall_evidence_complete = False
            wall_scope = "incomplete_thickness_exceeded_envelope"
            minimum = None
    return {
        "minimum_wall_thickness_coordinate_mm": (
            minimum["point_mm"] if minimum is not None else None
        ),
        "minimum_wall_thickness_mm": (
            minimum["thickness_mm"] if minimum is not None else None
        ),
        "wall_thickness_evidence_complete": wall_evidence_complete,
        "wall_thickness_probes": wall_results,
        "wall_thickness_scope": wall_scope,
        "wall_thickness_coverage": {
            "adequate": wall_evidence_complete,
            "bounded": True,
            "evaluated_sample_count": len(measured_walls),
            "requested_sample_count": len(wall_results),
            "critical_zone_ids": sorted(
                {
                    result["critical_zone_id"]
                    for result in wall_results
                    if result.get("critical_zone_id") is not None
                }
            ),
            "coverage_fraction": (
                min(
                    result["coverage_fraction"]
                    for result in wall_results
                    if result.get("coverage_fraction") is not None
                )
                if any(
                    result.get("coverage_fraction") is not None
                    for result in wall_results
                )
                else 0.0
            ),
            "required_coverage_fraction": (
                max(
                    result.get("required_coverage_fraction", 1.0)
                    for result in wall_results
                )
                if wall_results
                else 1.0
            ),
            "maximum_sample_spacing_mm": (
                max(
                    result["sample_spacing_mm"]
                    for result in wall_results
                    if result.get("sample_spacing_mm") is not None
                )
                if any(
                    result.get("sample_spacing_mm") is not None
                    for result in wall_results
                )
                else None
            ),
            "scope": wall_scope,
        },
        "wall_thickness_measurement_method_version": MEASUREMENT_METHOD_VERSION,
        "wall_thickness_uncertainty_mm": _GEOMETRIC_TOLERANCE_MM,
    }


def _hole_probe_results(
    holes: Sequence[Mapping[str, Any]], probes: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    if not isinstance(holes, (list, tuple)) or not all(
        isinstance(hole, Mapping) for hole in holes
    ):
        raise StepMeasurementError("measured holes must be a sequence of objects")
    if len(holes) > MAX_HOLE_FEATURES:
        raise StepMeasurementError("measured hole count exceeds its limit")
    if not isinstance(probes, (list, tuple)) or not all(
        isinstance(probe, Mapping) for probe in probes
    ):
        raise StepMeasurementError("hole probes must be a sequence of objects")
    if len(probes) > MAX_HOLE_PROBES:
        raise StepMeasurementError("hole probe count exceeds its limit")
    if len(holes) * len(probes) > MAX_HOLE_PROBE_PAIRS:
        raise StepMeasurementError("hole probe matching exceeds its pair limit")

    measured_holes: list[
        tuple[Mapping[str, Any], list[float], list[float], float, float]
    ] = []
    for hole_index, hole in enumerate(holes):
        axis = _vector3(
            hole.get("axis"), field=f"measured holes[{hole_index}].axis", normalize=True
        )
        center = _vector3(
            hole.get("center_mm"), field=f"measured holes[{hole_index}].center_mm"
        )
        diameter = _length_number(
            hole.get("diameter_mm"),
            field=f"measured holes[{hole_index}].diameter_mm",
        )
        length = _length_number(
            hole.get("length_mm"), field=f"measured holes[{hole_index}].length_mm"
        )
        if diameter <= 0.0 or length <= _GEOMETRIC_TOLERANCE_MM:
            raise StepMeasurementError("measured hole dimensions are invalid")
        measured_holes.append((hole, axis, center, diameter, length))

    probe_specs: list[dict[str, Any]] = []
    candidate_rows: list[
        list[tuple[bool, float, float, int, Mapping[str, Any]]]
    ] = []
    identifiers: set[str] = set()
    for index, probe in enumerate(probes):
        allowed = {
            "axis",
            "axial_tolerance_mm",
            "center_mm",
            "center_tolerance_mm",
            "diameter_mm",
            "diameter_tolerance_mm",
            "id",
        }
        if set(probe) - allowed or not {"center_mm", "diameter_mm"} <= set(probe):
            raise StepMeasurementError(f"hole probe {index} has an invalid shape")
        identifier = probe.get("id", f"hole-probe-{index:04d}")
        if not isinstance(identifier, str) or not identifier or identifier in identifiers:
            raise StepMeasurementError("hole probe IDs must be unique and non-empty")
        identifiers.add(identifier)
        center = _vector3(probe["center_mm"], field=f"hole_probes[{index}].center_mm")
        expected_axis = (
            _vector3(
                probe["axis"], field=f"hole_probes[{index}].axis", normalize=True
            )
            if "axis" in probe
            else None
        )
        expected_diameter = _finite_number(
            probe["diameter_mm"], field=f"hole_probes[{index}].diameter_mm"
        )
        center_tolerance = _finite_number(
            probe.get("center_tolerance_mm", 0.1),
            field=f"hole_probes[{index}].center_tolerance_mm",
        )
        diameter_tolerance = _finite_number(
            probe.get("diameter_tolerance_mm", 0.1),
            field=f"hole_probes[{index}].diameter_tolerance_mm",
        )
        axial_tolerance = _finite_number(
            probe.get("axial_tolerance_mm", center_tolerance),
            field=f"hole_probes[{index}].axial_tolerance_mm",
        )
        if (
            expected_diameter <= 0.0
            or center_tolerance < 0.0
            or diameter_tolerance < 0.0
            or axial_tolerance < 0.0
        ):
            raise StepMeasurementError("hole probe dimensions/tolerances are invalid")
        candidates: list[tuple[bool, float, float, int, Mapping[str, Any]]] = []
        for hole_index, (
            hole,
            axis,
            hole_center,
            hole_diameter,
            hole_length,
        ) in enumerate(measured_holes):
            delta = [
                center[axis_index] - hole_center[axis_index]
                for axis_index in range(3)
            ]
            axial = sum(delta[axis_index] * axis[axis_index] for axis_index in range(3))
            radial_vector = [
                delta[axis_index] - axial * axis[axis_index]
                for axis_index in range(3)
            ]
            center_error = math.sqrt(sum(value * value for value in radial_vector))
            diameter_error = abs(hole_diameter - expected_diameter)
            axial_error = max(0.0, abs(axial) - hole_length / 2.0)
            axis_matches = expected_axis is None or abs(
                sum(expected_axis[i] * axis[i] for i in range(3))
            ) >= 1.0 - 1e-6
            matched = (
                axis_matches
                and center_error <= center_tolerance
                and diameter_error <= diameter_tolerance
                and axial_error <= axial_tolerance
            )
            score = center_error / max(center_tolerance, 1e-9) + diameter_error / max(
                diameter_tolerance, 1e-9
            )
            score += axial_error / max(axial_tolerance, 1e-9)
            candidates.append((matched, score, center_error, hole_index, hole))
        candidates.sort(key=lambda item: (not item[0], item[1], item[2], item[3]))
        candidate_rows.append(candidates)
        probe_specs.append(
            {
                "axial_tolerance_mm": axial_tolerance,
                "expected_center_mm": center,
                "expected_diameter_mm": expected_diameter,
                "id": identifier,
            }
        )

    adjacency = [
        [candidate[3] for candidate in candidates if candidate[0]]
        for candidates in candidate_rows
    ]
    assigned_holes = _maximum_hole_probe_assignment(
        adjacency, hole_count=len(measured_holes)
    )

    results: list[dict[str, Any]] = []
    for probe_index, (spec, candidates) in enumerate(
        zip(probe_specs, candidate_rows, strict=True)
    ):
        assigned_hole = assigned_holes[probe_index]
        selected = None
        if assigned_hole is not None:
            selected = next(
                candidate
                for candidate in candidates
                if candidate[3] == assigned_hole
            )
        elif candidates:
            selected = candidates[0]
        results.append(
            {
                "actual": selected[4] if selected is not None else None,
                "center_error_mm": selected[2] if selected is not None else None,
                **spec,
                "matched": assigned_hole is not None,
            }
        )
    return results


def _maximum_hole_probe_assignment(
    adjacency: Sequence[Sequence[int]], *, hole_count: int
) -> list[int | None]:
    """Return a deterministic maximum-cardinality probe-to-hole assignment."""

    unmatched = -1
    hole_for_probe = [unmatched] * len(adjacency)
    probe_for_hole = [unmatched] * hole_count
    distances = [0] * len(adjacency)
    infinity = len(adjacency) + 1

    def build_layers() -> bool:
        queue: deque[int] = deque()
        for probe_index, hole_index in enumerate(hole_for_probe):
            if hole_index == unmatched:
                distances[probe_index] = 0
                queue.append(probe_index)
            else:
                distances[probe_index] = infinity
        found_augmenting_path = False
        while queue:
            probe_index = queue.popleft()
            for hole_index in adjacency[probe_index]:
                paired_probe = probe_for_hole[hole_index]
                if paired_probe == unmatched:
                    found_augmenting_path = True
                elif distances[paired_probe] == infinity:
                    distances[paired_probe] = distances[probe_index] + 1
                    queue.append(paired_probe)
        return found_augmenting_path

    def augment(probe_index: int) -> bool:
        for hole_index in adjacency[probe_index]:
            paired_probe = probe_for_hole[hole_index]
            if paired_probe == unmatched or (
                distances[paired_probe] == distances[probe_index] + 1
                and augment(paired_probe)
            ):
                hole_for_probe[probe_index] = hole_index
                probe_for_hole[hole_index] = probe_index
                return True
        distances[probe_index] = infinity
        return False

    while build_layers():
        for probe_index in range(len(adjacency)):
            if hole_for_probe[probe_index] == unmatched:
                augment(probe_index)

    return [None if hole == unmatched else hole for hole in hole_for_probe]


def measure_loaded_shape(
    loaded: Any,
    *,
    artifact_sha256: str | None = None,
    hole_probes: Sequence[Mapping[str, Any]] = (),
    wall_probes: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Return hash-bindable facts for every solid in independently loaded geometry."""

    try:
        if artifact_sha256 is not None and (
            type(artifact_sha256) is not str
            or len(artifact_sha256) != 64
            or any(character not in "0123456789abcdef" for character in artifact_sha256)
        ):
            raise StepMeasurementError(
                "artifact_sha256 must be lowercase hexadecimal"
            )
        selections = select_solid_set(loaded)
        records = [
            _solid_identity_record(
                selection,
                artifact_sha256=artifact_sha256,
                ordinal=index,
            )
            for index, selection in enumerate(selections)
        ]
        first_by_fingerprint: dict[str, dict[str, Any]] = {}
        duplicate_groups: list[dict[str, Any]] = []
        for record in records:
            fingerprint = record["geometry_fingerprint"]
            first = first_by_fingerprint.setdefault(fingerprint, record)
            if first is record:
                continue
            coincident = (
                record["aabb_mm"] == first["aabb_mm"]
                and record["center_of_mass_mm"] == first["center_of_mass_mm"]
            )
            record["duplicate_geometry_of"] = first["solid_id"]
            record["coincident_duplicate"] = coincident
            duplicate_groups.append(
                {
                    "solid_id": record["solid_id"],
                    "duplicate_of": first["solid_id"],
                    "coincident": coincident,
                    "geometry_fingerprint": fingerprint,
                }
            )

        import cadquery as cq

        aggregate_shape = (
            selections[0].solid
            if len(selections) == 1
            else cq.Compound.makeCompound([selection.solid for selection in selections])
        )
        bounding_box = measure_bounding_box(aggregate_shape)
        oriented_box = measure_oriented_bounding_box(aggregate_shape)
        volume = sum(float(record["volume_mm3"]) for record in records)
        center = [
            sum(
                float(record["center_of_mass_mm"][axis])
                * float(record["volume_mm3"])
                for record in records
            )
            / volume
            for axis in range(3)
        ]

        cylindrical_surfaces: list[dict[str, Any]] = []
        external_cylindrical_surfaces: list[dict[str, Any]] = []
        holes: list[dict[str, Any]] = []
        wall_summaries: list[dict[str, Any]] = []
        configured_wall_probes = list(wall_probes)
        for selection, record in zip(selections, records, strict=True):
            # A shaft's OUTSIDE diameter is a mating feature and nothing recorded it. The
            # Geneva's driven shaft measured 3 cylindrical faces, all is_internal=False, and
            # reached the placer with no mating feature at all.
            for outer in measure_external_cylindrical_surfaces(selection.solid):
                external_cylindrical_surfaces.append(
                    {**outer, "solid_id": record["solid_id"]}
                )
            for surface in measure_cylindrical_surfaces(selection.solid):
                face_indices = list(
                    surface.get("face_indices", [surface["face_index"]])
                )
                cylindrical_surfaces.append(
                    {
                        **surface,
                        "artifact_sha256": artifact_sha256,
                        "solid_id": record["solid_id"],
                        "topology_refs": [
                            {
                                "solid_id": record["solid_id"],
                                "kind": "face",
                                "index": face_index,
                            }
                            for face_index in face_indices
                        ],
                    }
                )
            for hole in measure_hole_sizes(selection.solid):
                face_indices = list(hole.get("face_indices", [hole["face_index"]]))
                holes.append(
                    {
                        **hole,
                        "artifact_sha256": artifact_sha256,
                        "solid_id": record["solid_id"],
                        "topology_refs": [
                            {
                                "solid_id": record["solid_id"],
                                "kind": "face",
                                "index": face_index,
                            }
                            for face_index in face_indices
                        ],
                    }
                )

            if configured_wall_probes and len(selections) > 1:
                selected_probes = [
                    {key: value for key, value in probe.items() if key != "solid_id"}
                    for probe in configured_wall_probes
                    if probe.get("solid_id") == record["solid_id"]
                ]
                if not selected_probes:
                    summary = {
                        "minimum_wall_thickness_coordinate_mm": None,
                        "minimum_wall_thickness_mm": None,
                        "wall_thickness_evidence_complete": False,
                        "wall_thickness_probes": [],
                        "wall_thickness_scope": "missing_configured_solid_coverage",
                    }
                else:
                    summary = measure_wall_thickness_summary(
                        selection.solid, selected_probes
                    )
            else:
                selected_probes = [
                    {key: value for key, value in probe.items() if key != "solid_id"}
                    for probe in configured_wall_probes
                ]
                summary = measure_wall_thickness_summary(
                    selection.solid, selected_probes
                )
            summary = {
                **summary,
                "solid_id": record["solid_id"],
                "coverage": {
                    "adequate": bool(summary["wall_thickness_evidence_complete"]),
                    "method": summary["wall_thickness_scope"],
                    "sample_count": len(summary["wall_thickness_probes"]),
                    "bounded": True,
                },
                "measurement_method_version": MEASUREMENT_METHOD_VERSION,
                "uncertainty_mm": _GEOMETRIC_TOLERANCE_MM,
            }
            wall_summaries.append(summary)

        wall_complete = bool(wall_summaries) and all(
            summary["wall_thickness_evidence_complete"]
            for summary in wall_summaries
        )
        measured_minima = [
            summary
            for summary in wall_summaries
            if summary["minimum_wall_thickness_mm"] is not None
        ]
        minimum_wall = (
            min(measured_minima, key=lambda summary: summary["minimum_wall_thickness_mm"])
            if wall_complete and len(measured_minima) == len(wall_summaries)
            else None
        )
        flat_wall_probes = [
            {**probe, "solid_id": summary["solid_id"]}
            for summary in wall_summaries
            for probe in summary["wall_thickness_probes"]
        ]
        facts = {
            "bounding_box_mm": bounding_box,
            "center_of_mass_mm": center,
            "coordinate_convention": "right-handed-z-up",
            "cylindrical_surfaces": cylindrical_surfaces,
            "external_cylindrical_surfaces": external_cylindrical_surfaces,
            "hole_probe_results": _hole_probe_results(holes, hole_probes),
            "holes": holes,
            # Scalar censuses of the two feature families measured just above.
            # The full records are rich but unbounded, so they are dropped before
            # evidence leaves containment -- which meant a verifier downstream could
            # never ask the most basic question about a part. These are bounded, carry
            # no machine-local paths, and ZERO IS A VALID ANSWER: that is what makes
            # "this part has no holes" provable rather than merely asserted.
            "hole_count": len(holes),
            "cylindrical_surface_count": len(cylindrical_surfaces),
            "scalar_measurements": measure_scalars(
                [selection.solid for selection in selections],
                holes=holes,
                center_of_mass_mm=center,
                oriented_size_mm=(oriented_box or {}).get("size_mm", ()),
                minimum_wall_thickness_mm=(
                    None
                    if minimum_wall is None
                    else minimum_wall["minimum_wall_thickness_mm"]
                ),
                volume_mm3=volume,
            ),
            "is_valid": True,
            "kind": "verified_step_measurements",
            "length_unit": "mm",
            "measurement_method_version": MEASUREMENT_METHOD_VERSION,
            "oriented_bounding_box_mm": oriented_box,
            "solid_count": len(selections),
            "solid_policy": "all_relevant_solids",
            "solids": records,
            "topology_duplicate_groups": duplicate_groups,
            "volume_mm3": volume,
            "minimum_wall_thickness_coordinate_mm": (
                None
                if minimum_wall is None
                else minimum_wall["minimum_wall_thickness_coordinate_mm"]
            ),
            "minimum_wall_thickness_mm": (
                None
                if minimum_wall is None
                else minimum_wall["minimum_wall_thickness_mm"]
            ),
            "minimum_wall_solid_id": (
                None if minimum_wall is None else minimum_wall["solid_id"]
            ),
            "wall_thickness_evidence_complete": wall_complete,
            "wall_thickness_probes": flat_wall_probes,
            "wall_thickness_scope": (
                wall_summaries[0]["wall_thickness_scope"]
                if len(wall_summaries) == 1
                else "all_solid_set_members"
            ),
            "wall_thickness_solid_summaries": wall_summaries,
        }
        return {"status": "ok", "facts": facts}
    except Exception as exc:
        return {
            "status": "error",
            "error_type": _bounded_error_type(exc),
            "error": _bounded_error(exc),
        }


def _read_regular_step(path: Path, *, include_bytes: bool) -> tuple[str, int, bytes | None]:
    if path.suffix.lower() not in {".step", ".stp"}:
        raise StepMeasurementError("geometry input must use .step or .stp")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise StepMeasurementError("STEP input cannot be securely opened") from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= MAX_STEP_BYTES:
            raise StepMeasurementError("STEP input is not a bounded regular file")
        digest = hashlib.sha256()
        size = 0
        chunks: list[bytes] = []
        while chunk := os.read(descriptor, _HASH_CHUNK_SIZE):
            size += len(chunk)
            if size > MAX_STEP_BYTES:
                raise StepMeasurementError("STEP input exceeds its byte limit")
            digest.update(chunk)
            if include_bytes:
                chunks.append(chunk)
        after = os.fstat(descriptor)
        if (
            (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
            or size != after.st_size
        ):
            raise StepMeasurementError("STEP input changed while being hashed")
        return digest.hexdigest(), size, b"".join(chunks) if include_bytes else None
    finally:
        os.close(descriptor)


def measure_step_file(
    path: str | os.PathLike[str],
    *,
    expected_sha256: str | None = None,
    hole_probes: Sequence[Mapping[str, Any]] = (),
    wall_probes: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Hash, independently import, measure, and re-hash one STEP file."""

    try:
        step_path = Path(path)
        before_sha256, before_size, source_bytes = _read_regular_step(
            step_path, include_bytes=True
        )
        if expected_sha256 is not None:
            if (
                not isinstance(expected_sha256, str)
                or len(expected_sha256) != 64
                or any(character not in "0123456789abcdef" for character in expected_sha256)
            ):
                raise StepMeasurementError(
                    "expected_sha256 must be lowercase hexadecimal"
                )
            if before_sha256 != expected_sha256:
                raise StepMeasurementError("STEP SHA-256 does not match expected provenance")
        assert source_bytes is not None
        import cadquery as cq

        with tempfile.TemporaryDirectory(prefix="lattice-step-measurement-") as temporary:
            staged_path = Path(temporary) / "raw_geometry.step"
            with staged_path.open("xb") as destination:
                destination.write(source_bytes)
                destination.flush()
                os.fsync(destination.fileno())
            staged_path.chmod(0o400)
            loaded = cq.importers.importStep(str(staged_path))
            result = measure_loaded_shape(
                loaded,
                artifact_sha256=before_sha256,
                hole_probes=hole_probes,
                wall_probes=wall_probes,
            )
            staged_sha256, staged_size, _ = _read_regular_step(
                staged_path, include_bytes=False
            )
            if (staged_sha256, staged_size) != (before_sha256, before_size):
                raise StepMeasurementError(
                    "private STEP staging changed during independent measurement"
                )
        after_sha256, after_size, _ = _read_regular_step(
            step_path, include_bytes=False
        )
        if (after_sha256, after_size) != (before_sha256, before_size):
            raise StepMeasurementError("STEP input changed during independent measurement")
        if result.get("status") == "ok":
            result["facts"] = {
                **result["facts"],
                "source_sha256": before_sha256,
                "source_size_bytes": before_size,
            }
        return result
    except Exception as exc:
        return {
            "status": "error",
            "error_type": _bounded_error_type(exc),
            "error": _bounded_error(exc),
        }


__all__ = [
    "StepMeasurementError",
    "evaluate_bound_condition",
    "measure_bounding_box",
    "measure_cylindrical_surfaces",
    "measure_hole_sizes",
    "measure_loaded_shape",
    "measure_oriented_bounding_box",
    "measure_step_file",
    "measure_volume",
    "measure_wall_thickness_probes",
    "measure_wall_thickness_summary",
    "select_single_solid",
    "select_solid_set",
]
