"""Deterministic physical postconditions for independently loaded geometry.

Constraint schema (all fields optional, but an empty object fails closed)::

    {
      "bounding_box": {"x_size": {"min": 10, "max": 12}},
      "volume_mm3": {"min": 100, "max": 200},
      "minimum_wall_thickness_mm": 1.5,
      "expected_holes": [{"id": "m1", "center_mm": [0, 0, 0],
                           "diameter_mm": 3, "center_tolerance_mm": 0.1,
                           "diameter_tolerance_mm": 0.1}],
      "boundary": {"min_mm": [-10, -10, -10], "max_mm": [10, 10, 10]},
      "keepouts": [{"id": "pcb", "kind": "box", "center_mm": [0, 0, 0],
                    "size_mm": [20, 10, 2], "minimum_clearance_mm": 0}]
    }
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from OCP.BRepExtrema import (
    BRepExtrema_DistShapeShape as _EXPECTED_DISTANCE_SOLVER_TYPE,
)
from OCP.gp import gp_Pnt as _EXPECTED_CLOSEST_POINT_TYPE

from cad_runner.step_measurements import (
    StepMeasurementError,
    measure_hole_sizes,
    measure_wall_thickness_summary,
    select_single_solid,
)


MAX_ABS_COORDINATE_MM = 1_000_000.0
MAX_LENGTH_MM = 2_000_000.0
MAX_EXPECTED_HOLES = 256
MAX_MEASURED_HOLES = 4096
MAX_HOLE_MATCH_PAIRS = 65_536
MAX_REFERENCES = 256
MAX_CLEARANCE_SOLUTIONS = 4_096
_CLEARANCE_COMPARISON_TOLERANCE_MM = 1e-9
_EVIDENCE_LENGTH_ABS_TOLERANCE_MM = 1e-7
_EVIDENCE_LENGTH_MAX_TOLERANCE_MM = 1e-5
_EVIDENCE_VOLUME_ABS_TOLERANCE_MM3 = 1e-6
_EVIDENCE_VOLUME_MAX_TOLERANCE_MM3 = 1e-3
_EVIDENCE_REL_TOLERANCE = 1e-10
_CONSTRAINT_KEYS = {
    "boundary",
    "bounding_box",
    "clashes",
    "expected_holes",
    "keepouts",
    "minimum_wall_thickness_mm",
    "volume_mm3",
}
_BOUNDING_BOX_FIELDS = (
    "x_min",
    "x_max",
    "y_min",
    "y_max",
    "z_min",
    "z_max",
    "x_size",
    "y_size",
    "z_size",
)


class PhysicalCheckError(ValueError):
    """A physical constraint is malformed or cannot be evaluated safely."""


def _finite_float(value: object) -> float | None:
    if type(value) not in (int, float):
        return None
    try:
        result = float(value)
    except (OverflowError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _safe_coordinate(value: object) -> list[float] | None:
    if type(value) not in (list, tuple) or len(value) != 3:
        return None
    result = [_finite_float(component) for component in value]
    if any(
        component is None or abs(component) > MAX_ABS_COORDINATE_MM
        for component in result
    ):
        return None
    return [component for component in result if component is not None]


def _bounded_utf8_prefix(value: str, *, limit: int) -> str:
    """Return at most ``limit`` UTF-8 bytes without encoding all of ``value``."""

    if limit <= 0:
        return ""
    # A Unicode code point occupies at least one UTF-8 byte, so at most ``limit``
    # characters can contribute to the result.  This keeps the temporary encoded
    # value bounded even when a kernel exception owns a very large message.
    encoded = value[:limit].encode("utf-8", errors="replace")[:limit]
    return encoded.decode("utf-8", errors="ignore")


def _bounded_exception_type(error: BaseException, *, limit: int = 128) -> str:
    try:
        name = type(error).__name__
    except BaseException:
        name = "Exception"
    if type(name) is not str or not name:
        name = "Exception"
    return _bounded_utf8_prefix(name, limit=limit) or "Exception"


def _bounded_error(error: BaseException, *, limit: int = 1024) -> str:
    """Format an exception without invoking arbitrary ``__str__`` implementations."""

    if limit <= 0:
        return ""
    try:
        arguments = error.args
    except BaseException:
        arguments = ()
    if type(arguments) is tuple:
        # Exception messages raised by Python and the geometry kernel normally
        # live in a string or bytes argument.  Inspect only a bounded prefix of
        # the tuple and never stringify an arbitrary argument.
        for argument in arguments[:16]:
            if type(argument) is str and argument:
                return _bounded_utf8_prefix(argument, limit=limit)
            if type(argument) is bytes and argument:
                decoded = argument[:limit].decode("utf-8", errors="replace")
                return _bounded_utf8_prefix(decoded, limit=limit)
    unavailable = f"{_bounded_exception_type(error)}: message unavailable"
    return _bounded_utf8_prefix(unavailable, limit=limit)


def _cadquery_shape_types() -> tuple[type, ...]:
    import cadquery as cq

    return tuple(
        candidate
        for name in (
            "Compound",
            "CompSolid",
            "Edge",
            "Face",
            "Shape",
            "Shell",
            "Solid",
            "Vertex",
            "Wire",
        )
        if isinstance(candidate := getattr(cq, name, None), type)
    )


def _topods_shape_types() -> tuple[type, ...]:
    from OCP import TopoDS

    return tuple(
        candidate
        for name in (
            "TopoDS_Compound",
            "TopoDS_CompSolid",
            "TopoDS_Edge",
            "TopoDS_Face",
            "TopoDS_Shape",
            "TopoDS_Shell",
            "TopoDS_Solid",
            "TopoDS_Vertex",
            "TopoDS_Wire",
        )
        if isinstance(candidate := getattr(TopoDS, name, None), type)
    )


def _number(value: object, *, field: str, minimum: float | None = None) -> float:
    result = _finite_float(value)
    if result is None:
        raise PhysicalCheckError(f"{field} must be a finite number")
    if abs(result) > MAX_ABS_COORDINATE_MM:
        raise PhysicalCheckError(f"{field} exceeds the coordinate bound")
    if minimum is not None and result < minimum:
        raise PhysicalCheckError(f"{field} must be at least {minimum}")
    return result


def _volume_number(value: object, *, field: str) -> float:
    result = _finite_float(value)
    if result is None:
        raise PhysicalCheckError(f"{field} must be a finite number")
    if result < 0.0 or result > 1e18:
        raise PhysicalCheckError(f"{field} must be a bounded non-negative volume")
    return result


def _length_number(value: object, *, field: str) -> float:
    result = _finite_float(value)
    if result is None:
        raise PhysicalCheckError(f"{field} must be a finite number")
    if result < 0.0 or result > MAX_LENGTH_MM:
        raise PhysicalCheckError(f"{field} must be a bounded non-negative length")
    return result


def _vector3(value: object, *, field: str) -> list[float]:
    if type(value) not in (list, tuple) or len(value) != 3:
        raise PhysicalCheckError(f"{field} must contain exactly three numbers")
    return [
        _number(component, field=f"{field}[{index}]")
        for index, component in enumerate(value)
    ]


def _length_vector3(value: object, *, field: str) -> list[float]:
    if type(value) not in (list, tuple) or len(value) != 3:
        raise PhysicalCheckError(f"{field} must contain exactly three numbers")
    return [
        _length_number(component, field=f"{field}[{index}]")
        for index, component in enumerate(value)
    ]


def _direction(value: object, *, field: str) -> list[float]:
    vector = _vector3(value, field=field)
    norm = math.sqrt(sum(component * component for component in vector))
    if norm <= 1e-9:
        raise PhysicalCheckError(f"{field} must be a non-zero direction")
    return [component / norm for component in vector]


def _record(
    *,
    identifier: str,
    kind: str,
    passed: bool,
    target: Mapping[str, Any],
    measured: Mapping[str, Any],
    requirement: Mapping[str, Any],
    fail_coordinate_mm: Sequence[float] | None = None,
) -> dict[str, Any]:
    return {
        "fail_coordinate_mm": (
            _safe_coordinate(fail_coordinate_mm) if not passed else None
        ),
        "id": identifier,
        "kind": kind,
        "measured": dict(measured),
        "requirement": dict(requirement),
        "severity": "hard",
        "status": "pass" if passed else "fail",
        "target": dict(target),
    }


def _single_solid(shape: Any) -> Any:
    import cadquery as cq

    allowed_types = (*_cadquery_shape_types(), cq.Workplane)
    if type(shape) not in allowed_types:
        raise PhysicalCheckError(
            "physical geometry must be an exact CadQuery workplane or shape"
        )
    try:
        return select_single_solid(shape)
    except StepMeasurementError as exc:
        raise PhysicalCheckError(_bounded_error(exc)) from exc


def _evidence_matches(
    measured: float,
    live: float,
    *,
    absolute_tolerance: float,
    maximum_tolerance: float,
) -> bool:
    relative_tolerance = min(
        max(abs(measured), abs(live)) * _EVIDENCE_REL_TOLERANCE,
        maximum_tolerance,
    )
    return abs(measured - live) <= max(absolute_tolerance, relative_tolerance)


def _point_coordinates(point: Any, *, field: str) -> list[float]:
    result: list[float] = []
    for axis in "xyz":
        value = getattr(point, axis, None)
        if value is None:
            accessor = getattr(point, axis.upper(), None)
            value = accessor() if callable(accessor) else accessor
        result.append(_number(value, field=f"{field}.{axis}"))
    return result


def _validate_measurement_protocol(measurements: Mapping[str, Any]) -> None:
    expected_strings = {
        "coordinate_convention": "right-handed-z-up",
        "kind": "verified_step_measurements",
        "length_unit": "mm",
    }
    for field, expected in expected_strings.items():
        if type(measurements.get(field)) is not str or measurements[field] != expected:
            raise PhysicalCheckError(
                f"measurements.{field} must be exactly {expected!r}"
            )
    if measurements.get("is_valid") is not True:
        raise PhysicalCheckError("measurements.is_valid must be exactly true")
    if type(measurements.get("solid_count")) is not int or measurements["solid_count"] != 1:
        raise PhysicalCheckError("measurements.solid_count must be the integer 1")


def _validate_measurements_against_solid(
    solid: Any, measurements: Mapping[str, Any]
) -> dict[str, Any]:
    import cadquery as cq

    measured_box = _validated_bbox(measurements)
    try:
        live_raw_box = solid.BoundingBox()
        if type(live_raw_box) is not cq.BoundBox:
            raise PhysicalCheckError(
                "selected solid returned an invalid bounding box"
            )
        live_volume = _volume_number(solid.Volume(), field="selected_solid.volume_mm3")
        live_raw_center = solid.Center()
        if type(live_raw_center) is not cq.Vector:
            raise PhysicalCheckError("selected solid returned an invalid center")
        live_center = _point_coordinates(
            live_raw_center, field="selected_solid.center_of_mass_mm"
        )
        live_box = {
            "x_min": _number(live_raw_box.xmin, field="selected_solid.x_min"),
            "x_max": _number(live_raw_box.xmax, field="selected_solid.x_max"),
            "y_min": _number(live_raw_box.ymin, field="selected_solid.y_min"),
            "y_max": _number(live_raw_box.ymax, field="selected_solid.y_max"),
            "z_min": _number(live_raw_box.zmin, field="selected_solid.z_min"),
            "z_max": _number(live_raw_box.zmax, field="selected_solid.z_max"),
        }
    except PhysicalCheckError:
        raise
    except Exception as exc:
        raise PhysicalCheckError(
            f"selected solid could not be independently measured: {_bounded_error(exc)}"
        ) from exc
    for axis in "xyz":
        live_box[f"{axis}_size"] = live_box[f"{axis}_max"] - live_box[f"{axis}_min"]

    for field in _BOUNDING_BOX_FIELDS:
        if not _evidence_matches(
            measured_box[field],
            live_box[field],
            absolute_tolerance=_EVIDENCE_LENGTH_ABS_TOLERANCE_MM,
            maximum_tolerance=_EVIDENCE_LENGTH_MAX_TOLERANCE_MM,
        ):
            raise PhysicalCheckError(
                f"measurements.bounding_box_mm.{field} does not match the selected solid"
            )

    measured_volume = _volume_number(
        measurements.get("volume_mm3"), field="measurements.volume_mm3"
    )
    if measured_volume <= 0.0 or live_volume <= 0.0:
        raise PhysicalCheckError("measurements must prove positive selected-solid volume")
    if not _evidence_matches(
        measured_volume,
        live_volume,
        absolute_tolerance=_EVIDENCE_VOLUME_ABS_TOLERANCE_MM3,
        maximum_tolerance=_EVIDENCE_VOLUME_MAX_TOLERANCE_MM3,
    ):
        raise PhysicalCheckError(
            "measurements.volume_mm3 does not match the selected solid"
        )

    measured_center = _vector3(
        measurements.get("center_of_mass_mm"),
        field="measurements.center_of_mass_mm",
    )
    for index, axis in enumerate("xyz"):
        if not _evidence_matches(
            measured_center[index],
            live_center[index],
            absolute_tolerance=_EVIDENCE_LENGTH_ABS_TOLERANCE_MM,
            maximum_tolerance=_EVIDENCE_LENGTH_MAX_TOLERANCE_MM,
        ):
            raise PhysicalCheckError(
                f"measurements.center_of_mass_mm[{axis}] does not match the selected solid"
            )

    verified_measurements = dict(measurements)
    verified_measurements.update(
        {
            "bounding_box_mm": live_box,
            "center_of_mass_mm": live_center,
            "volume_mm3": live_volume,
        }
    )
    return verified_measurements


def _derived_evidence_matches(measured: object, live: object) -> bool:
    """Compare plain derived evidence without invoking custom equality hooks."""

    measured_type = type(measured)
    live_type = type(live)
    if measured_type is bool or live_type is bool:
        return measured_type is bool and live_type is bool and measured is live
    if measured_type is dict or live_type is dict:
        if measured_type is not dict or live_type is not dict:
            return False
        if any(type(key) is not str for key in measured) or any(
            type(key) is not str for key in live
        ):
            return False
        if set(measured) != set(live):
            return False
        return all(
            _derived_evidence_matches(measured[key], live[key]) for key in measured
        )
    container_types = (list, tuple)
    if measured_type in container_types or live_type in container_types:
        if measured_type not in container_types or live_type not in container_types:
            return False
        return len(measured) == len(live) and all(
            _derived_evidence_matches(measured_item, live_item)
            for measured_item, live_item in zip(measured, live, strict=True)
        )
    number_types = (int, float)
    if measured_type in number_types or live_type in number_types:
        return (
            measured_type in number_types
            and live_type in number_types
            and measured == live
        )
    if measured_type is str or live_type is str:
        return measured_type is str and live_type is str and measured == live
    return measured is None and live is None


def _live_derived_measurements(
    solid: Any,
    measurements: Mapping[str, Any],
    constraints: Mapping[str, Any],
    *,
    wall_probes: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Replace authorization-sensitive derived facts with fresh solid measurements."""

    live = dict(measurements)
    if "expected_holes" in constraints:
        live_holes = measure_hole_sizes(solid)
        if not _derived_evidence_matches(measurements.get("holes"), live_holes):
            raise PhysicalCheckError(
                "measurements.holes do not match freshly measured selected-solid holes"
            )
        live["holes"] = live_holes
    if "minimum_wall_thickness_mm" in constraints:
        live_wall = measure_wall_thickness_summary(solid, wall_probes)
        for field in (
            "minimum_wall_thickness_coordinate_mm",
            "minimum_wall_thickness_mm",
            "wall_thickness_evidence_complete",
            "wall_thickness_scope",
        ):
            if not _derived_evidence_matches(
                measurements.get(field), live_wall[field]
            ):
                raise PhysicalCheckError(
                    f"measurements.{field} does not match fresh wall evidence"
                )
        live.update(live_wall)
    return live


def _range(
    value: object, *, field: str, volume: bool = False, length: bool = False
) -> dict[str, float]:
    if type(value) is not dict or not value:
        raise PhysicalCheckError(f"{field} must contain min and/or max")
    if any(type(key) is not str for key in value):
        raise PhysicalCheckError(f"{field} keys must be exact strings")
    if set(value) - {"min", "max"}:
        raise PhysicalCheckError(f"{field} must contain min and/or max")
    result: dict[str, float] = {}
    validator = _volume_number if volume else _length_number if length else _number
    if "min" in value:
        result["min"] = validator(value["min"], field=f"{field}.min")
    if "max" in value:
        result["max"] = validator(value["max"], field=f"{field}.max")
    if "min" in result and "max" in result and result["min"] > result["max"]:
        raise PhysicalCheckError(f"{field} min exceeds max")
    return result


def _within(
    measured: float,
    requirement: Mapping[str, float],
    *,
    absolute_tolerance: float = 1e-7,
    maximum_tolerance: float = 1e-5,
) -> bool:
    def tolerance(boundary: float) -> float:
        return min(
            max(absolute_tolerance, max(abs(measured), abs(boundary)) * 1e-12),
            maximum_tolerance,
        )

    def at_least(value: float, minimum: float) -> bool:
        return value >= minimum - tolerance(minimum)

    def at_most(value: float, maximum: float) -> bool:
        return value <= maximum + tolerance(maximum)

    return (
        ("min" not in requirement or at_least(measured, requirement["min"]))
        and ("max" not in requirement or at_most(measured, requirement["max"]))
    )


def _validated_bbox(measurements: Mapping[str, Any]) -> dict[str, float]:
    raw = measurements.get("bounding_box_mm")
    if type(raw) is not dict:
        raise PhysicalCheckError("measurements omit complete bounding_box_mm evidence")
    if any(type(key) is not str for key in raw):
        raise PhysicalCheckError(
            "measurements.bounding_box_mm keys must be exact strings"
        )
    if set(raw) != set(_BOUNDING_BOX_FIELDS):
        raise PhysicalCheckError("measurements omit complete bounding_box_mm evidence")
    box = {
        field: (
            _length_number(raw[field], field=f"measurements.bounding_box_mm.{field}")
            if field.endswith("_size")
            else _number(raw[field], field=f"measurements.bounding_box_mm.{field}")
        )
        for field in _BOUNDING_BOX_FIELDS
    }
    for axis in "xyz":
        minimum = box[f"{axis}_min"]
        maximum = box[f"{axis}_max"]
        size = box[f"{axis}_size"]
        if minimum >= maximum or size <= 0.0 or not math.isclose(
            size, maximum - minimum, rel_tol=1e-9, abs_tol=1e-7
        ):
            raise PhysicalCheckError(
                f"measurements bounding_box_mm has inconsistent {axis}-axis evidence"
            )
    return box


def _bbox_checks(
    measurements: Mapping[str, Any], constraint: object
) -> list[dict[str, Any]]:
    if type(constraint) is not dict or not constraint:
        raise PhysicalCheckError("bounding_box must be a non-empty object")
    if any(type(key) is not str for key in constraint):
        raise PhysicalCheckError("bounding_box keys must be exact strings")
    if set(constraint) - set(_BOUNDING_BOX_FIELDS):
        raise PhysicalCheckError("bounding_box contains an unsupported field")
    box = _validated_bbox(measurements)
    results = []
    for field in _BOUNDING_BOX_FIELDS:
        if field not in constraint:
            continue
        measured = (
            _length_number(box.get(field), field=f"measurements.bounding_box_mm.{field}")
            if field.endswith("_size")
            else _number(box.get(field), field=f"measurements.bounding_box_mm.{field}")
        )
        requirement = _range(
            constraint[field],
            field=f"bounding_box.{field}",
            length=field.endswith("_size"),
        )
        if field.endswith("_size") and any(value < 0.0 for value in requirement.values()):
            raise PhysicalCheckError(f"bounding_box.{field} cannot be negative")
        passed = _within(measured, requirement)
        coordinate = None
        if not passed:
            centers = {
                axis: (float(box[f"{axis}_min"]) + float(box[f"{axis}_max"])) / 2.0
                for axis in "xyz"
            }
            axis = field[0]
            side = "max" if field.endswith("_max") or field.endswith("_size") else "min"
            centers[axis] = float(box[f"{axis}_{side}"])
            coordinate = [centers[axis_name] for axis_name in "xyz"]
        results.append(
            _record(
                identifier=f"bbox-{field.replace('_', '-')}",
                kind="bounding_box",
                passed=passed,
                target={"field": field},
                measured={"value_mm": measured},
                requirement={f"{key}_mm": value for key, value in requirement.items()},
                fail_coordinate_mm=coordinate,
            )
        )
    return results


def _volume_check(
    measurements: Mapping[str, Any], constraint: object
) -> dict[str, Any]:
    requirement = _range(constraint, field="volume_mm3", volume=True)
    measured = _volume_number(
        measurements.get("volume_mm3"), field="measurements.volume_mm3"
    )
    return _record(
        identifier="volume",
        kind="volume",
        passed=_within(
            measured,
            requirement,
            absolute_tolerance=_EVIDENCE_VOLUME_ABS_TOLERANCE_MM3,
            maximum_tolerance=_EVIDENCE_VOLUME_MAX_TOLERANCE_MM3,
        ),
        target={"geometry": "raw_geometry.step"},
        measured={"volume_mm3": measured},
        requirement={f"{key}_mm3": value for key, value in requirement.items()},
        fail_coordinate_mm=measurements.get("center_of_mass_mm"),
    )


def _wall_check(
    measurements: Mapping[str, Any], constraint: object
) -> dict[str, Any]:
    required = _number(
        constraint, field="minimum_wall_thickness_mm", minimum=0.0
    )
    measured_raw = measurements.get("minimum_wall_thickness_mm")
    evidence_complete = measurements.get("wall_thickness_evidence_complete") is True
    if measured_raw is None or not evidence_complete:
        measured = None
        passed = False
    else:
        measured = _number(
            measured_raw, field="measurements.minimum_wall_thickness_mm", minimum=0.0
        )
        passed = measured >= required
    return _record(
        identifier="minimum-wall-thickness",
        kind="wall_thickness",
        passed=passed,
        target={"geometry": "raw_geometry.step"},
        measured={
            "evidence_complete": evidence_complete,
            "minimum_wall_thickness_mm": measured,
            "scope": measurements.get("wall_thickness_scope"),
        },
        requirement={"minimum_mm": required},
        fail_coordinate_mm=(
            measurements.get("minimum_wall_thickness_coordinate_mm")
            or measurements.get("center_of_mass_mm")
        ),
    )


def _hole_checks(
    measurements: Mapping[str, Any], constraint: object
) -> list[dict[str, Any]]:
    if type(constraint) not in (list, tuple) or not constraint:
        raise PhysicalCheckError("expected_holes must be a non-empty list")
    holes = measurements.get("holes")
    if type(holes) is not list:
        raise PhysicalCheckError("measurements omit holes")
    if len(constraint) > MAX_EXPECTED_HOLES or len(holes) > MAX_MEASURED_HOLES:
        raise PhysicalCheckError("hole evidence count exceeds its limit")
    if len(constraint) * len(holes) > MAX_HOLE_MATCH_PAIRS:
        raise PhysicalCheckError("hole matching pair count exceeds its limit")
    measured_holes: list[dict[str, Any]] = []
    for index, candidate in enumerate(holes):
        if type(candidate) is not dict:
            raise PhysicalCheckError(f"measured holes[{index}] is malformed")
        if any(type(key) is not str for key in candidate):
            raise PhysicalCheckError(
                f"measured holes[{index}] keys must be exact strings"
            )
        center = _vector3(candidate.get("center_mm"), field=f"holes[{index}].center_mm")
        diameter = _number(
            candidate.get("diameter_mm"),
            field=f"holes[{index}].diameter_mm",
            minimum=0.0,
        )
        if diameter <= 0.0:
            raise PhysicalCheckError("measured hole diameter must be positive")
        axis = _direction(candidate.get("axis"), field=f"holes[{index}].axis")
        length = _number(
            candidate.get("length_mm"),
            field=f"holes[{index}].length_mm",
            minimum=0.0,
        )
        if length <= 0.0:
            raise PhysicalCheckError("measured hole length must be positive")
        measured_holes.append(
            {
                "axis": axis,
                "center_mm": center,
                "diameter_mm": diameter,
                "index": index,
                "length_mm": length,
            }
        )

    identifiers: set[str] = set()
    expected_holes: list[dict[str, Any]] = []
    for index, expected in enumerate(constraint):
        allowed = {
            "axis",
            "axis_tolerance_degrees",
            "axial_tolerance_mm",
            "center_mm",
            "center_tolerance_mm",
            "diameter_mm",
            "diameter_tolerance_mm",
            "id",
            "minimum_length_mm",
        }
        if type(expected) is not dict:
            raise PhysicalCheckError(f"expected_holes[{index}] is malformed")
        if any(type(key) is not str for key in expected):
            raise PhysicalCheckError(
                f"expected_holes[{index}] keys must be exact strings"
            )
        if set(expected) - allowed or not {
            "center_mm",
            "diameter_mm",
            "id",
        } <= set(expected):
            raise PhysicalCheckError(f"expected_holes[{index}] is malformed")
        identifier = expected["id"]
        if type(identifier) is not str or not identifier or identifier in identifiers:
            raise PhysicalCheckError("expected hole IDs must be unique and non-empty")
        identifiers.add(identifier)
        center = _vector3(expected["center_mm"], field=f"expected_holes[{index}].center_mm")
        diameter = _number(
            expected["diameter_mm"],
            field=f"expected_holes[{index}].diameter_mm",
            minimum=0.0,
        )
        if diameter <= 0.0:
            raise PhysicalCheckError("expected hole diameter must be positive")
        center_tolerance = _number(
            expected.get("center_tolerance_mm", 0.1),
            field=f"expected_holes[{index}].center_tolerance_mm",
            minimum=0.0,
        )
        diameter_tolerance = _number(
            expected.get("diameter_tolerance_mm", 0.1),
            field=f"expected_holes[{index}].diameter_tolerance_mm",
            minimum=0.0,
        )
        expected_axis = (
            _direction(expected["axis"], field=f"expected_holes[{index}].axis")
            if "axis" in expected
            else None
        )
        axis_tolerance = _number(
            expected.get("axis_tolerance_degrees", 1.0),
            field=f"expected_holes[{index}].axis_tolerance_degrees",
            minimum=0.0,
        )
        if axis_tolerance > 90.0:
            raise PhysicalCheckError("hole axis tolerance must not exceed 90 degrees")
        axial_tolerance = _length_number(
            expected.get("axial_tolerance_mm", center_tolerance),
            field=f"expected_holes[{index}].axial_tolerance_mm",
        )
        minimum_length = _number(
            expected.get("minimum_length_mm", 0.0),
            field=f"expected_holes[{index}].minimum_length_mm",
            minimum=0.0,
        )
        expected_holes.append(
            {
                "axis": expected_axis,
                "axis_tolerance_degrees": axis_tolerance,
                "axial_tolerance_mm": axial_tolerance,
                "center_mm": center,
                "center_tolerance_mm": center_tolerance,
                "diameter_mm": diameter,
                "diameter_tolerance_mm": diameter_tolerance,
                "id": identifier,
                "minimum_length_mm": minimum_length,
            }
        )

    edges: dict[str, list[tuple[float, int, float, float]]] = {
        expected["id"]: [] for expected in expected_holes
    }
    for expected in expected_holes:
        for measured in measured_holes:
            delta = [
                expected["center_mm"][index] - measured["center_mm"][index]
                for index in range(3)
            ]
            axial = sum(delta[index] * measured["axis"][index] for index in range(3))
            center_error = math.sqrt(
                sum(
                    (delta[index] - axial * measured["axis"][index]) ** 2
                    for index in range(3)
                )
            )
            diameter_error = abs(expected["diameter_mm"] - measured["diameter_mm"])
            axis_error = (
                math.degrees(
                    math.acos(
                        max(
                            -1.0,
                            min(
                                1.0,
                                abs(
                                    sum(
                                        expected["axis"][index]
                                        * measured["axis"][index]
                                        for index in range(3)
                                    )
                                ),
                            ),
                        )
                    )
                )
                if expected["axis"] is not None
                else 0.0
            )
            length_shortfall = max(
                0.0, expected["minimum_length_mm"] - measured["length_mm"]
            )
            axial_excess = max(
                0.0,
                abs(axial)
                - measured["length_mm"] / 2.0
                - expected["axial_tolerance_mm"],
            )
            if (
                center_error <= expected["center_tolerance_mm"]
                and diameter_error <= expected["diameter_tolerance_mm"]
                and axis_error <= expected["axis_tolerance_degrees"]
                and length_shortfall <= 1e-9
                and axial_excess <= 1e-9
            ):
                score = center_error / max(expected["center_tolerance_mm"], 1e-9)
                score += diameter_error / max(
                    expected["diameter_tolerance_mm"], 1e-9
                )
                score += axis_error / max(expected["axis_tolerance_degrees"], 1e-9)
                edges[expected["id"]].append(
                    (score, measured["index"], center_error, diameter_error)
                )
    for candidates in edges.values():
        candidates.sort()

    assignments: dict[str, tuple[int, float, float]] = {}
    owner_by_measured: dict[int, str] = {}

    def assign(expected_id: str, visited: set[int]) -> bool:
        for _, measured_index, center_error, diameter_error in edges[expected_id]:
            if measured_index in visited:
                continue
            visited.add(measured_index)
            previous = owner_by_measured.get(measured_index)
            if previous is not None and not assign(previous, visited):
                continue
            owner_by_measured[measured_index] = expected_id
            assignments[expected_id] = (
                measured_index,
                center_error,
                diameter_error,
            )
            return True
        return False

    for expected_id in sorted(edges, key=lambda item: (len(edges[item]), item)):
        assign(expected_id, set())

    results = []
    for expected in sorted(expected_holes, key=lambda item: item["id"]):
        assignment = assignments.get(expected["id"])
        nearest = None
        nearest_distance = math.inf
        diameter_error = None
        if assignment is not None:
            measured_index, nearest_distance, diameter_error = assignment
            nearest = measured_holes[measured_index]
        elif measured_holes:
            nearest = min(
                measured_holes,
                key=lambda item: (
                    math.dist(expected["center_mm"], item["center_mm"]),
                    item["index"],
                ),
            )
            nearest_distance = math.dist(expected["center_mm"], nearest["center_mm"])
            diameter_error = abs(expected["diameter_mm"] - nearest["diameter_mm"])
        passed = assignment is not None
        results.append(
            _record(
                identifier=f"hole-{expected['id']}",
                kind="hole",
                passed=passed,
                target={
                    "axis": expected["axis"],
                    "center_mm": expected["center_mm"],
                    "hole_id": expected["id"],
                },
                measured={
                    "center_error_mm": nearest_distance if nearest is not None else None,
                    "diameter_error_mm": diameter_error,
                    "nearest_hole": nearest,
                },
                requirement={
                    "center_tolerance_mm": expected["center_tolerance_mm"],
                    "diameter_mm": expected["diameter_mm"],
                    "diameter_tolerance_mm": expected["diameter_tolerance_mm"],
                    "axial_tolerance_mm": expected["axial_tolerance_mm"],
                    "maximum_axis_error_degrees": expected[
                        "axis_tolerance_degrees"
                    ],
                    "minimum_length_mm": expected["minimum_length_mm"],
                },
                fail_coordinate_mm=(
                    nearest["center_mm"] if nearest is not None else expected["center_mm"]
                ),
            )
        )
    return results


def _boundary_check(
    measurements: Mapping[str, Any], constraint: object
) -> dict[str, Any]:
    if type(constraint) is not dict:
        raise PhysicalCheckError("boundary must define min_mm and max_mm")
    if any(type(key) is not str for key in constraint):
        raise PhysicalCheckError("boundary keys must be exact strings")
    if set(constraint) - {
        "max_mm",
        "min_mm",
        "tolerance_mm",
    } or not {"max_mm", "min_mm"} <= set(constraint):
        raise PhysicalCheckError("boundary must define min_mm and max_mm")
    minimum = _vector3(constraint["min_mm"], field="boundary.min_mm")
    maximum = _vector3(constraint["max_mm"], field="boundary.max_mm")
    tolerance = _length_number(
        constraint.get("tolerance_mm", 0.0), field="boundary.tolerance_mm"
    )
    if any(minimum[index] >= maximum[index] for index in range(3)):
        raise PhysicalCheckError("boundary min_mm must be less than max_mm")
    box = _validated_bbox(measurements)
    measured_min = [
        _number(box.get(f"{axis}_min"), field=f"bounding_box.{axis}_min")
        for axis in "xyz"
    ]
    measured_max = [
        _number(box.get(f"{axis}_max"), field=f"bounding_box.{axis}_max")
        for axis in "xyz"
    ]
    violation: tuple[int, float] | None = None
    for index in range(3):
        if measured_min[index] < minimum[index] - tolerance:
            violation = (index, measured_min[index])
            break
        if measured_max[index] > maximum[index] + tolerance:
            violation = (index, measured_max[index])
            break
    passed = violation is None
    coordinate = None
    if violation is not None:
        index, value = violation
        coordinate = [
            (measured_min[axis] + measured_max[axis]) / 2.0 for axis in range(3)
        ]
        coordinate[index] = value
    return _record(
        identifier="boundary-envelope",
        kind="boundary",
        passed=passed,
        target={"geometry": "raw_geometry.step"},
        measured={"max_mm": measured_max, "min_mm": measured_min},
        requirement={
            "max_mm": maximum,
            "min_mm": minimum,
            "tolerance_mm": tolerance,
        },
        fail_coordinate_mm=coordinate,
    )


def _reference_shape(spec: Mapping[str, Any], *, field: str) -> Any:
    import cadquery as cq

    def exact_workplane(value: Any) -> Any:
        if type(value) is not cq.Workplane:
            raise PhysicalCheckError(
                "reference construction returned an invalid CadQuery workplane"
            )
        return value

    def exact_shape(value: Any) -> Any:
        if type(value) is cq.Solid:
            return value
        if type(value) is cq.Compound:
            solids = value.Solids()
            if (
                type(solids) is list
                and len(solids) == 1
                and type(solids[0]) is cq.Solid
            ):
                return solids[0]
        raise PhysicalCheckError(
            "reference construction returned an invalid CadQuery shape"
        )

    kind = spec.get("kind")
    if type(kind) is not str:
        raise PhysicalCheckError("reference kind must be box or cylinder")
    center = _vector3(spec.get("center_mm"), field=f"{field}.center_mm")
    if kind == "box":
        if set(spec) - {
            "center_mm",
            "id",
            "kind",
            "minimum_clearance_mm",
            "size_mm",
        } or "size_mm" not in spec:
            raise PhysicalCheckError("box reference has an invalid shape")
        size = _length_vector3(spec["size_mm"], field=f"{field}.size_mm")
        if any(value <= 0.0 for value in size):
            raise PhysicalCheckError("reference box size must be positive")
        workplane = exact_workplane(cq.Workplane("XY"))
        workplane = exact_workplane(workplane.box(*size))
        workplane = exact_workplane(workplane.translate(center))
        return exact_shape(workplane.val()), center
    if kind == "cylinder":
        if set(spec) - {
            "center_mm",
            "diameter_mm",
            "height_mm",
            "id",
            "kind",
            "minimum_clearance_mm",
        } or not {"diameter_mm", "height_mm"} <= set(spec):
            raise PhysicalCheckError("cylinder reference has an invalid shape")
        diameter = _length_number(
            spec["diameter_mm"], field=f"{field}.diameter_mm"
        )
        height = _length_number(spec["height_mm"], field=f"{field}.height_mm")
        if diameter <= 0.0 or height <= 0.0:
            raise PhysicalCheckError("reference cylinder dimensions must be positive")
        workplane = exact_workplane(cq.Workplane("XY"))
        workplane = exact_workplane(workplane.circle(diameter / 2.0))
        workplane = exact_workplane(workplane.extrude(height / 2.0, both=True))
        workplane = exact_workplane(workplane.translate(center))
        return exact_shape(workplane.val()), center
    raise PhysicalCheckError("reference kind must be box or cylinder")


def _common_center(common: Any, fallback: Sequence[float]) -> list[float]:
    import cadquery as cq

    try:
        box = common.BoundingBox()
        if type(box) is not cq.BoundBox:
            raise PhysicalCheckError(
                "intersection returned an invalid bounding box"
            )
        return [
            (
                _number(box.xmin, field="intersection.bounding_box.x_min")
                + _number(box.xmax, field="intersection.bounding_box.x_max")
            )
            / 2.0,
            (
                _number(box.ymin, field="intersection.bounding_box.y_min")
                + _number(box.ymax, field="intersection.bounding_box.y_max")
            )
            / 2.0,
            (
                _number(box.zmin, field="intersection.bounding_box.z_min")
                + _number(box.zmax, field="intersection.bounding_box.z_max")
            )
            / 2.0,
        ]
    except Exception:
        return list(fallback)


def _distance_details(solid: Any, reference: Any) -> tuple[float, list[float]]:
    from OCP import BRepExtrema

    solid_wrapped = solid.wrapped
    reference_wrapped = reference.wrapped
    if (
        type(solid_wrapped) not in _topods_shape_types()
        or type(reference_wrapped) not in _topods_shape_types()
    ):
        raise PhysicalCheckError(
            "clearance inputs returned invalid wrapped geometry"
        )
    calculator = BRepExtrema.BRepExtrema_DistShapeShape(
        solid_wrapped, reference_wrapped
    )
    if type(calculator) is not _EXPECTED_DISTANCE_SOLVER_TYPE:
        raise PhysicalCheckError("clearance solver returned an invalid result object")
    perform_result = calculator.Perform()
    if perform_result is not True:
        raise PhysicalCheckError(
            "clearance solver returned an invalid execution result"
        )
    completed = calculator.IsDone()
    if completed is not True:
        raise PhysicalCheckError("clearance solver returned no closest point")
    solution_count = calculator.NbSolution()
    if type(solution_count) is not int or solution_count < 1:
        raise PhysicalCheckError("clearance solver returned no closest point")
    if solution_count > MAX_CLEARANCE_SOLUTIONS:
        raise PhysicalCheckError("clearance solver returned too many closest points")
    distance = _finite_float(calculator.Value())
    if distance is None or distance < 0.0 or distance > MAX_LENGTH_MM:
        raise PhysicalCheckError("clearance solver returned invalid evidence")
    point_evidence = []
    for solution in range(1, solution_count + 1):
        solid_point = calculator.PointOnShape1(solution)
        reference_point = calculator.PointOnShape2(solution)
        if (
            type(solid_point) is not _EXPECTED_CLOSEST_POINT_TYPE
            or type(reference_point) is not _EXPECTED_CLOSEST_POINT_TYPE
        ):
            raise PhysicalCheckError(
                "clearance solver returned invalid closest points"
            )
        coordinate = _safe_coordinate(
            [solid_point.X(), solid_point.Y(), solid_point.Z()]
        )
        reference_coordinate = _safe_coordinate(
            [reference_point.X(), reference_point.Y(), reference_point.Z()]
        )
        if coordinate is None or reference_coordinate is None:
            raise PhysicalCheckError("clearance solver returned invalid evidence")
        point_distance = math.dist(coordinate, reference_coordinate)
        if not _evidence_matches(
            point_distance,
            distance,
            absolute_tolerance=_EVIDENCE_LENGTH_ABS_TOLERANCE_MM,
            maximum_tolerance=_EVIDENCE_LENGTH_MAX_TOLERANCE_MM,
        ):
            raise PhysicalCheckError(
                "clearance solver distance does not match its closest points"
            )
        point_evidence.append((point_distance, coordinate))
    if not point_evidence:
        raise PhysicalCheckError("clearance solver returned invalid evidence")
    closest_distance, closest_coordinate = min(
        point_evidence,
        key=lambda item: (item[0], tuple(item[1])),
    )
    return min(distance, closest_distance), closest_coordinate


def _reference_checks(
    solid: Any, references: object, *, category: str
) -> list[dict[str, Any]]:
    if type(references) not in (list, tuple) or not references:
        raise PhysicalCheckError(f"{category} must be a non-empty list")
    if len(references) > MAX_REFERENCES:
        raise PhysicalCheckError(f"{category} count exceeds its limit")
    results = []
    identifiers: set[str] = set()
    singular = "clash" if category == "clashes" else "keepout"
    normalized_references = []
    for index, spec in enumerate(references):
        if type(spec) is not dict:
            raise PhysicalCheckError(f"{category}[{index}] must be an object")
        if any(type(key) is not str for key in spec):
            raise PhysicalCheckError(
                f"{category}[{index}] keys must be exact strings"
            )
        identifier = spec.get("id")
        if type(identifier) is not str or not identifier or identifier in identifiers:
            raise PhysicalCheckError("reference IDs must be unique and non-empty")
        identifiers.add(identifier)
        normalized_references.append((identifier, spec))
    for identifier, spec in sorted(normalized_references, key=lambda item: item[0]):
        minimum_clearance = None
        failure_coordinate = None
        try:
            field = f"{category}[{identifier!r}]"
            failure_coordinate = _safe_coordinate(spec.get("center_mm"))
            minimum_clearance = _length_number(
                spec.get("minimum_clearance_mm", 0.0),
                field=f"{field}.minimum_clearance_mm",
            )
            reference, fallback_center = _reference_shape(spec, field=field)
            failure_coordinate = fallback_center
            common = solid.intersect(reference)
            if common is None:
                raise PhysicalCheckError("intersection returned no result")
            if type(common) not in _cadquery_shape_types():
                raise PhysicalCheckError(
                    "intersection returned an invalid CadQuery shape"
                )
            common_volume = _finite_float(common.Volume())
            if common_volume is None or common_volume < 0.0:
                raise PhysicalCheckError("intersection returned an invalid common volume")
            if common_volume > 0.0:
                clearance = 0.0
                coordinate = _common_center(common, fallback_center)
            else:
                clearance, coordinate = _distance_details(solid, reference)
            passed = (
                common_volume == 0.0
                and clearance + _CLEARANCE_COMPARISON_TOLERANCE_MM
                >= minimum_clearance
            )
            results.append(
                _record(
                    identifier=f"{singular}-{identifier}",
                    kind="clash_clearance",
                    passed=passed,
                    target={"reference_id": identifier, "reference_kind": spec["kind"]},
                    measured={
                        "clearance_mm": clearance,
                        "common_volume_mm3": common_volume,
                    },
                    requirement={
                        "clearance_comparison_tolerance_mm": (
                            _CLEARANCE_COMPARISON_TOLERANCE_MM
                        ),
                        "maximum_common_volume_mm3": 0.0,
                        "minimum_clearance_mm": minimum_clearance,
                    },
                    fail_coordinate_mm=coordinate,
                )
            )
        except Exception as exc:
            results.append(
                _record(
                    identifier=f"{singular}-{identifier}",
                    kind="clash_clearance",
                    passed=False,
                    target={"reference_id": identifier},
                    measured={"error": _bounded_error(exc)},
                    requirement=(
                        {"minimum_clearance_mm": minimum_clearance}
                        if minimum_clearance is not None
                        else {"evaluable": True}
                    ),
                    fail_coordinate_mm=failure_coordinate,
                )
            )
    return results


def evaluate_physical_postconditions(
    shape: Any,
    measurements: Mapping[str, Any],
    constraints: Mapping[str, Any],
    *,
    wall_probes: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Evaluate every configured postcondition, failing closed on bad evidence."""

    try:
        solid = _single_solid(shape)
        if type(measurements) is not dict:
            raise PhysicalCheckError("measurements must be an object")
        if any(type(key) is not str for key in measurements):
            raise PhysicalCheckError("measurement keys must be exact strings")
        _validate_measurement_protocol(measurements)
        verified_measurements = _validate_measurements_against_solid(
            solid, measurements
        )
        if type(constraints) is not dict or not constraints:
            raise PhysicalCheckError("constraints must be a non-empty object")
        if any(type(key) is not str for key in constraints):
            raise PhysicalCheckError("constraint keys must be exact strings")
        unknown = set(constraints) - _CONSTRAINT_KEYS
        if unknown:
            raise PhysicalCheckError(
                "constraints contain unsupported fields: "
                + ", ".join(sorted(unknown))
            )
        checked_measurements = _live_derived_measurements(
            solid,
            verified_measurements,
            constraints,
            wall_probes=wall_probes,
        )
        results: list[dict[str, Any]] = []
        if "bounding_box" in constraints:
            results.extend(
                _bbox_checks(checked_measurements, constraints["bounding_box"])
            )
        if "volume_mm3" in constraints:
            results.append(
                _volume_check(checked_measurements, constraints["volume_mm3"])
            )
        if "minimum_wall_thickness_mm" in constraints:
            results.append(
                _wall_check(
                    checked_measurements,
                    constraints["minimum_wall_thickness_mm"],
                )
            )
        if "expected_holes" in constraints:
            results.extend(
                _hole_checks(checked_measurements, constraints["expected_holes"])
            )
        if "boundary" in constraints:
            results.append(
                _boundary_check(checked_measurements, constraints["boundary"])
            )
        if "keepouts" in constraints:
            results.extend(
                _reference_checks(solid, constraints["keepouts"], category="keepouts")
            )
        if "clashes" in constraints:
            results.extend(
                _reference_checks(solid, constraints["clashes"], category="clashes")
            )
        if not results:
            raise PhysicalCheckError("constraints produced no physical checks")
        for result in results:
            if (
                result["status"] == "fail"
                and result["kind"] != "validation_error"
                and result["fail_coordinate_mm"] is None
            ):
                raise PhysicalCheckError(
                    f"physical check {result['id']} lacks a finite failure coordinate"
                )
        return sorted(results, key=lambda item: item["id"])
    except Exception as exc:
        return [
            _record(
                identifier="physical-validation-config",
                kind="validation_error",
                passed=False,
                target={"geometry": "raw_geometry.step"},
                measured={
                    "error": _bounded_error(exc),
                    "error_type": _bounded_exception_type(exc),
                },
                requirement={"evaluable": True},
            )
        ]


__all__ = [
    "PhysicalCheckError",
    "evaluate_physical_postconditions",
]
