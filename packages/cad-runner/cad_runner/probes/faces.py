"""Duck-typed CadQuery/OpenCascade outer-face classification helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from math import cos, isfinite, radians, sqrt
from typing import Any

BOUNDARY_DIRECTIONS = ("+x", "-x", "+y", "-y", "+z", "-z")
Vector3 = tuple[float, float, float]
Bounds = tuple[float, float, float, float, float, float]
_MISSING = object()


@dataclass(frozen=True)
class FaceClassification:
    """Immutable metadata for one planar face on an outer boundary."""
    direction: str
    face_index: int
    center: Vector3
    normal: Vector3
    area: float
    surface_type: str
    face: Any = field(repr=False, compare=False)

    @property
    def original_face(self) -> Any:
        """Return the original backend face."""
        return self.face


def _read(obj: Any, name: str) -> Any:
    try:
        value = getattr(obj, name)
        return value() if callable(value) else value
    except Exception:
        return _MISSING


def _num(value: Any) -> float | None:
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if isfinite(value) else None


def _xyz(value: Any) -> Vector3 | None:
    if value is None or value is _MISSING or isinstance(value, (str, bytes)):
        return None
    for name in ("toTuple", "Coord", "XYZ"):
        converted = _read(value, name)
        if converted is not _MISSING and converted is not value:
            result = _xyz(converted)
            if result is not None:
                return result
    for names in (("x", "y", "z"), ("X", "Y", "Z")):
        parts = tuple(_read(value, name) for name in names)
        if _MISSING not in parts:
            values = tuple(_num(part) for part in parts)
            if None not in values:
                return values  # type: ignore[return-value]
    try:
        parts = tuple(value)
    except Exception:
        return None
    values = tuple(_num(part) for part in parts)
    return values if len(values) == 3 and None not in values else None  # type: ignore[return-value]


def _center(face: Any) -> tuple[Any, Vector3 | None]:
    for name in ("Center", "center", "CenterOfMass"):
        raw = _read(face, name)
        center = _xyz(raw)
        if center is not None:
            return raw, center
    return None, None


def _normal(face: Any, center: Any) -> Vector3 | None:
    for name in ("normalAt", "normal_at", "outwardNormal", "outward_normal", "normal"):
        try:
            member = getattr(face, name)
        except Exception:
            continue
        attempts = ((), (center,)) if callable(member) and center is not None else ((),)
        for args in attempts:
            try:
                raw = member(*args) if callable(member) else member
            except Exception:
                continue
            value = _xyz(raw)
            if value is None and not isinstance(raw, (str, bytes)):
                try:
                    value = next(
                        candidate
                        for item in raw
                        if (candidate := _xyz(item)) is not None
                    )
                except (TypeError, StopIteration):
                    value = None
            if value is None:
                continue
            length = sqrt(sum(component * component for component in value))
            if length > 0.0 and isfinite(length):
                return tuple(component / length for component in value)  # type: ignore[return-value]
    return None


def _surface_type(face: Any) -> str | None:
    for name in ("geomType", "GeomType", "surfaceType", "surface_type"):
        raw = _read(face, name)
        if raw is not _MISSING and raw is not None:
            enum_name = _read(raw, "name")
            return str(raw if enum_name is _MISSING else enum_name)
    for name in ("isPlanar", "is_planar"):
        planar = _read(face, name)
        if planar is not _MISSING and bool(planar):
            return "PLANE"
    return None


def _values(shape: Any) -> tuple[Any, ...] | None:
    """Return values from a Workplane-like ``vals()`` protocol, if present."""

    raw = _read(shape, "vals")
    if raw is _MISSING or raw is shape or isinstance(raw, (str, bytes)):
        return None
    try:
        return tuple(raw)
    except Exception:
        return None


def _face_values(candidate: Any, names: tuple[str, ...] = ("Faces", "faces")) -> list[Any] | None:
    for name in names:
        raw = _read(candidate, name)
        if raw is _MISSING:
            continue
        selected = _read(raw, "vals")
        if selected is not _MISSING:
            raw = selected
        try:
            return list(raw)
        except Exception:
            continue
    return None


def _faces(shape: Any) -> list[Any]:
    values = _values(shape)
    if values is not None:
        # CadQuery's selector defines the public face order for a multi-object
        # Workplane.  Keep that order instead of regrouping faces by object.
        selected = _face_values(shape, ("faces",))
        if selected is not None:
            return selected

        combined: list[Any] = []
        found = False
        for value in values:
            faces = _face_values(value)
            if faces is not None:
                combined.extend(faces)
                found = True
        if found:
            return combined

    for candidate in _shape_candidates(shape):
        faces = _face_values(candidate)
        if faces is not None:
            return faces
    return []


def _shape_candidates(shape: Any) -> tuple[Any, ...]:
    """Return a wrapper followed by all distinct underlying shape values."""

    candidates = [shape]
    values = _values(shape)
    if values is not None:
        candidates.extend(values)
    value = _read(shape, "val")
    if value is not _MISSING:
        candidates.append(value)

    distinct: list[Any] = []
    for candidate in candidates:
        if not any(candidate is existing for existing in distinct):
            distinct.append(candidate)
    return tuple(distinct)


def _box_gap(box: Any) -> float:
    gaps = []
    for name in ("gap", "Gap", "GetGap"):
        gap = _num(_read(box, name))
        if gap is not None and gap >= 0:
            gaps.append(gap)

    wrapped = _read(box, "wrapped")
    if wrapped is not _MISSING and wrapped is not box:
        gap = _num(_read(wrapped, "GetGap"))
        if gap is not None and gap >= 0:
            gaps.append(gap)
    return max(gaps, default=0.0)


def _box_bounds(box: Any) -> Bounds | None:
    pairs = (("xmin", "xMin"), ("xmax", "xMax"), ("ymin", "yMin"),
             ("ymax", "yMax"), ("zmin", "zMin"), ("zmax", "zMax"))
    values = []
    for names in pairs:
        found = None
        for name in names:
            found = _num(_read(box, name))
            if found is not None:
                break
        values.append(found)
    if None in values:
        raw = _read(box, "Get")
        if raw is _MISSING:
            raw = box
        try:
            occ = tuple(_num(item) for item in raw)
        except Exception:
            return None
        if len(occ) != 6 or None in occ:
            return None
        values = [occ[0], occ[3], occ[1], occ[4], occ[2], occ[5]]
    result = tuple(values)  # type: ignore[assignment]
    return result if result[0] <= result[1] and result[2] <= result[3] and result[4] <= result[5] else None


def _candidate_bounds(candidate: Any) -> tuple[Bounds, float] | None:
    for name in ("BoundingBox", "bounding_box", "bbox"):
        box = _read(candidate, name)
        if box is _MISSING:
            continue
        bounds = _box_bounds(box)
        if bounds is not None:
            return bounds, _box_gap(box)
    return None


def _union_bounds(items: list[tuple[Bounds, float]]) -> tuple[Bounds, Bounds]:
    bounds = (
        min(item[0][0] for item in items),
        max(item[0][1] for item in items),
        min(item[0][2] for item in items),
        max(item[0][3] for item in items),
        min(item[0][4] for item in items),
        max(item[0][5] for item in items),
    )
    gaps = tuple(
        max(item[1] for item in items if item[0][index] == bounds[index])
        for index in range(6)
    )
    return bounds, gaps  # type: ignore[return-value]


def _bounds_and_gaps(shape: Any) -> tuple[Bounds, Bounds] | None:
    values = _values(shape)
    if values is not None and len(values) > 1:
        items = [_candidate_bounds(value) for value in values]
        if any(item is None for item in items):
            return None
        return _union_bounds(items)  # type: ignore[arg-type]

    for candidate in _shape_candidates(shape):
        item = _candidate_bounds(candidate)
        if item is not None:
            bounds, gap = item
            return bounds, (gap,) * 6
    return None


def _bounds(shape: Any) -> Bounds | None:
    data = _bounds_and_gaps(shape)
    return None if data is None else data[0]


def _direction(normal: Vector3, tolerance: float) -> str | None:
    axis = max(range(3), key=lambda index: abs(normal[index]))
    if abs(normal[axis]) + 1e-15 < cos(radians(tolerance)):
        return None
    return ("+" if normal[axis] >= 0 else "-") + ("x", "y", "z")[axis]


def classify_face_direction(face: Any, angular_tolerance_degrees: float = 5.0) -> str | None:
    """Return the cardinal direction nearest the outward normal, or ``None``."""
    tolerance = _num(angular_tolerance_degrees)
    raw_center, _ = _center(face)
    normal = _normal(face, raw_center)
    if tolerance is None or not 0 <= tolerance <= 90 or normal is None:
        return None
    return _direction(normal, tolerance)


def classify_faces(shape: Any, angular_tolerance_degrees: float = 5.0,
                   boundary_tolerance: float = 1e-7) -> dict[str, list[FaceClassification]]:
    """Group only planar faces at shape bounding-box extremes under six keys."""
    result = {direction: [] for direction in BOUNDARY_DIRECTIONS}
    angle = _num(angular_tolerance_degrees)
    boundary = _num(boundary_tolerance)
    boundary_data = _bounds_and_gaps(shape)
    if (angle is None or boundary is None or boundary_data is None
            or not 0 <= angle <= 90 or boundary < 0):
        return result
    bounds, gaps = boundary_data
    targets = {"+x": (0, bounds[1], gaps[1]), "-x": (0, bounds[0], gaps[0]),
               "+y": (1, bounds[3], gaps[3]), "-y": (1, bounds[2], gaps[2]),
               "+z": (2, bounds[5], gaps[5]), "-z": (2, bounds[4], gaps[4])}
    for index, face in enumerate(_faces(shape)):
        kind = _surface_type(face)
        raw_center, center = _center(face)
        normal = _normal(face, raw_center)
        planar = kind and kind.upper().replace("::", ".").rsplit(".", 1)[-1] in {"PLANE", "PLANAR", "GEOMABS_PLANE"}
        if not planar or center is None or normal is None:
            continue
        direction = _direction(normal, angle)
        if direction is not None:
            axis, extreme, gap = targets[direction]
            if abs(center[axis] - extreme) <= boundary + gap:
                result[direction].append(FaceClassification(
                    direction, index, center, normal, _area(face), kind, face))
    return result


def _area(face: Any) -> float:
    for name in ("Area", "area"):
        area = _num(_read(face, name))
        if area is not None and area >= 0:
            return area
    return 0.0


parse_face_orientations = classify_faces
__all__ = ["BOUNDARY_DIRECTIONS", "FaceClassification", "classify_face_direction",
           "classify_faces", "parse_face_orientations"]
