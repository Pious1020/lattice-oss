"""Thickness measurements derived from classified planar boundary faces.

The helpers in this module deliberately measure between face planes rather than
copying dimensions from a shape's bounding box.  This keeps the result tied to
the geometry that the face classifier actually identified as an outer boundary.
Malformed faces and incomplete direction groups are ignored so callers can use
the probes while inspecting partially supported OpenCascade geometry.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from math import cos, isfinite, radians, sqrt
from typing import Any

from .faces import classify_faces


_AXES: dict[str, tuple[float, float, float]] = {
    "x": (1.0, 0.0, 0.0),
    "y": (0.0, 1.0, 0.0),
    "z": (0.0, 0.0, 1.0),
}


@dataclass(frozen=True)
class ThicknessMeasurement:
    """An immutable measurement between two opposite planar boundary groups."""

    axis: str
    negative_direction: str
    positive_direction: str
    distance: float
    negative_face_indices: tuple[int, ...]
    positive_face_indices: tuple[int, ...]


@dataclass(frozen=True)
class _PlaneSample:
    """The small subset of a classified face needed for plane separation."""

    face_index: int
    center: tuple[float, float, float]
    normal: tuple[float, float, float]


def _coordinates(value: Any) -> tuple[float, float, float] | None:
    """Return finite XYZ coordinates from CadQuery vectors or simple triples."""

    if value is None:
        return None

    to_tuple = getattr(value, "toTuple", None)
    if callable(to_tuple):
        try:
            value = to_tuple()
        except Exception:
            return None

    for names in (("x", "y", "z"), ("X", "Y", "Z")):
        try:
            components = tuple(float(getattr(value, name)) for name in names)
        except (AttributeError, TypeError, ValueError):
            continue
        if all(isfinite(component) for component in components):
            return components  # type: ignore[return-value]

    if isinstance(value, (str, bytes)):
        return None
    try:
        components = tuple(float(component) for component in value)
    except (TypeError, ValueError):
        return None
    if len(components) == 3 and all(isfinite(component) for component in components):
        return components  # type: ignore[return-value]
    return None


def _unit(
    vector: tuple[float, float, float] | None,
) -> tuple[float, float, float] | None:
    if vector is None:
        return None
    magnitude = sqrt(sum(component * component for component in vector))
    if not isfinite(magnitude) or magnitude == 0.0:
        return None
    return tuple(component / magnitude for component in vector)  # type: ignore[return-value]


def _record_value(record: Any, name: str) -> Any:
    if isinstance(record, Mapping):
        return record.get(name)
    return getattr(record, name, None)


def _face_index(record: Any) -> int | None:
    value = _record_value(record, "face_index")
    if value is None and isinstance(record, int) and not isinstance(record, bool):
        value = record
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0:
        return None
    return value


def _shape_faces(shape: Any) -> tuple[Any, ...]:
    """Best-effort extraction supporting both CadQuery Shapes and Workplanes."""

    faces_method = getattr(shape, "Faces", None)
    if callable(faces_method):
        try:
            return tuple(faces_method())
        except Exception:
            return ()

    select_faces = getattr(shape, "faces", None)
    if callable(select_faces):
        try:
            selected = select_faces()
        except Exception:
            pass
        else:
            try:
                selected_values = getattr(selected, "vals", None)
            except Exception:
                selected_values = None
            if callable(selected_values):
                try:
                    return tuple(selected_values())
                except Exception:
                    pass
            try:
                return tuple(selected)
            except Exception:
                pass

    values_method = getattr(shape, "vals", None)
    if callable(values_method):
        try:
            values = tuple(values_method())
        except Exception:
            values = None
        if values is not None:
            flattened: list[Any] = []
            for value in values:
                value_faces = getattr(value, "Faces", None)
                if not callable(value_faces):
                    continue
                try:
                    flattened.extend(value_faces())
                except Exception:
                    continue
            if flattened or not values:
                return tuple(flattened)

    value_method = getattr(shape, "val", None)
    if callable(value_method):
        try:
            value = value_method()
        except Exception:
            return ()
        if value is not shape:
            value_faces = getattr(value, "Faces", None)
            if callable(value_faces):
                try:
                    return tuple(value_faces())
                except Exception:
                    return ()
    return ()


def _face_is_planar(face: Any) -> bool:
    """Reject known curved geometry while allowing lightweight test doubles."""

    if face is None:
        return True
    geometry_method = getattr(face, "geomType", None)
    if not callable(geometry_method):
        return True
    try:
        return str(geometry_method()).upper() == "PLANE"
    except Exception:
        return False


def _record_is_planar(record: Any) -> bool:
    for name in ("geometry_type", "geom_type", "surface_type"):
        hint = _record_value(record, name)
        if hint is not None:
            hint = getattr(hint, "name", getattr(hint, "value", hint))
            normalized = str(hint).upper().replace("::", ".").rsplit(".", 1)[-1]
            return normalized in {"PLANE", "PLANAR", "GEOMABS_PLANE"}
    return True


def _face_center(face: Any) -> tuple[float, float, float] | None:
    center_method = getattr(face, "Center", None)
    if not callable(center_method):
        return None
    try:
        return _coordinates(center_method())
    except Exception:
        return None


def _face_normal(face: Any) -> tuple[float, float, float] | None:
    normal_method = getattr(face, "normalAt", None)
    if not callable(normal_method):
        return None
    try:
        value = normal_method()
    except Exception:
        return None
    normal = _coordinates(value)
    if normal is not None:
        return normal
    if isinstance(value, Iterable) and not isinstance(value, (str, bytes)):
        for item in value:
            normal = _coordinates(item)
            if normal is not None:
                return normal
    return None


def _normalise_direction(value: Any) -> str | None:
    enum_value = getattr(value, "value", value)
    text = str(enum_value).strip().lower().replace(" ", "_")
    aliases = {
        "+x": "+x",
        "x+": "+x",
        "positive_x": "+x",
        "x_positive": "+x",
        "-x": "-x",
        "x-": "-x",
        "negative_x": "-x",
        "x_negative": "-x",
        "+y": "+y",
        "y+": "+y",
        "positive_y": "+y",
        "y_positive": "+y",
        "-y": "-y",
        "y-": "-y",
        "negative_y": "-y",
        "y_negative": "-y",
        "+z": "+z",
        "z+": "+z",
        "positive_z": "+z",
        "z_positive": "+z",
        "-z": "-z",
        "z-": "-z",
        "negative_z": "-z",
        "z_negative": "-z",
    }
    return aliases.get(text.removeprefix("direction."))


def _records_by_direction(classifications: Any) -> dict[str, tuple[Any, ...]]:
    """Normalise the classifier mapping without requiring a concrete container."""

    groups: dict[str, list[Any]] = {
        direction: []
        for direction in ("-x", "+x", "-y", "+y", "-z", "+z")
    }
    if not isinstance(classifications, Mapping):
        return {direction: () for direction in groups}

    for raw_direction, raw_records in classifications.items():
        direction = _normalise_direction(raw_direction)
        if direction is None or raw_records is None:
            continue
        if isinstance(raw_records, Iterable) and not isinstance(
            raw_records, (str, bytes, Mapping)
        ):
            try:
                groups[direction].extend(raw_records)
            except Exception:
                continue
        else:
            groups[direction].append(raw_records)
    return {direction: tuple(records) for direction, records in groups.items()}


def _samples(
    records: tuple[Any, ...],
    faces: tuple[Any, ...],
    expected_normal: tuple[float, float, float],
    cosine_threshold: float,
) -> tuple[_PlaneSample, ...]:
    samples: list[_PlaneSample] = []
    seen: set[int] = set()
    for record in records:
        index = _face_index(record)
        if index is None or index in seen or not _record_is_planar(record):
            continue

        if faces and index >= len(faces):
            continue

        face = faces[index] if index < len(faces) else None
        if not _face_is_planar(face):
            continue
        center = _coordinates(_record_value(record, "center")) or _face_center(face)
        normal = _unit(
            _coordinates(_record_value(record, "normal")) or _face_normal(face)
        )
        if center is None or normal is None:
            continue
        alignment = sum(a * b for a, b in zip(normal, expected_normal))
        if alignment < cosine_threshold:
            continue
        samples.append(_PlaneSample(index, center, normal))
        seen.add(index)
    return tuple(samples)


def _validated_tolerances(
    angular_tolerance_degrees: float, boundary_tolerance: float
) -> tuple[float, float] | None:
    try:
        angular = float(angular_tolerance_degrees)
        boundary = float(boundary_tolerance)
    except (TypeError, ValueError, OverflowError):
        return None
    if not isfinite(angular) or not 0.0 <= angular <= 90.0:
        return None
    if not isfinite(boundary) or boundary < 0.0:
        return None
    return cos(radians(angular)), boundary


def measure_thickness(
    shape: Any,
    classifications: Any = None,
    angular_tolerance_degrees: float = 5.0,
    boundary_tolerance: float = 1e-7,
) -> dict[str, ThicknessMeasurement]:
    """Measure separations between classified opposite planar boundaries.

    A result is emitted for an axis only when both directional boundary groups
    contain usable planar faces.  For split or repeated boundary faces, the
    smallest strictly positive center-plane projection is used.  Unsupported or
    malformed geometry is skipped rather than causing the entire probe to fail.
    """

    tolerances = _validated_tolerances(
        angular_tolerance_degrees, boundary_tolerance
    )
    if tolerances is None:
        return {}
    cosine_threshold, _ = tolerances
    opposite_cosine_threshold = cos(
        radians(min(180.0, 2.0 * float(angular_tolerance_degrees)))
    )

    if classifications is None:
        classifications = classify_faces(
            shape,
            angular_tolerance_degrees=angular_tolerance_degrees,
            boundary_tolerance=boundary_tolerance,
        )

    groups = _records_by_direction(classifications)
    faces = _shape_faces(shape)
    measurements: dict[str, ThicknessMeasurement] = {}

    for axis, axis_vector in _AXES.items():
        negative_direction = f"-{axis}"
        positive_direction = f"+{axis}"
        negative_vector = tuple(-component for component in axis_vector)
        negative = _samples(
            groups[negative_direction], faces, negative_vector, cosine_threshold
        )
        positive = _samples(
            groups[positive_direction], faces, axis_vector, cosine_threshold
        )
        if not negative or not positive:
            continue

        best: tuple[float, _PlaneSample, _PlaneSample] | None = None
        for negative_sample in negative:
            for positive_sample in positive:
                opposite_alignment = -sum(
                    a * b
                    for a, b in zip(negative_sample.normal, positive_sample.normal)
                )
                if opposite_alignment < opposite_cosine_threshold:
                    continue

                # The normalized difference is the shared normal of antiparallel
                # planes, with small angular noise averaged out symmetrically.
                shared_normal = _unit(
                    tuple(
                        positive_component - negative_component
                        for positive_component, negative_component in zip(
                            positive_sample.normal, negative_sample.normal
                        )
                    )
                )
                if shared_normal is None:
                    continue
                delta = tuple(
                    upper - lower
                    for lower, upper in zip(
                        negative_sample.center, positive_sample.center
                    )
                )
                separation = sum(
                    component * normal_component
                    for component, normal_component in zip(delta, shared_normal)
                )
                if not isfinite(separation) or separation <= 0.0:
                    continue
                candidate_key = (
                    separation,
                    negative_sample.face_index,
                    positive_sample.face_index,
                )
                if best is None or candidate_key < (
                    best[0],
                    best[1].face_index,
                    best[2].face_index,
                ):
                    best = (separation, negative_sample, positive_sample)

        if best is None:
            continue

        distance, negative_face, positive_face = best

        measurements[axis] = ThicknessMeasurement(
            axis=axis,
            negative_direction=negative_direction,
            positive_direction=positive_direction,
            distance=distance,
            negative_face_indices=(negative_face.face_index,),
            positive_face_indices=(positive_face.face_index,),
        )

    return measurements


def probe_dimensions(
    shape: Any,
    classifications: Any = None,
    angular_tolerance_degrees: float = 5.0,
    boundary_tolerance: float = 1e-7,
) -> dict[str, float]:
    """Compatibility wrapper returning only numeric X/Y/Z distances."""

    return {
        axis: measurement.distance
        for axis, measurement in measure_thickness(
            shape,
            classifications=classifications,
            angular_tolerance_degrees=angular_tolerance_degrees,
            boundary_tolerance=boundary_tolerance,
        ).items()
    }
