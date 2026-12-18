"""Host-owned cylindrical interface dimensions and measured fit verification.

The fit contract is intentionally split into two layers:

* :class:`HostOwnedSizeFact` is the single basic-size fact from which every
  participating recipe parameter is derived.
* :func:`measure_cylindrical_feature` imports and measures the produced STEP
  artifact.  :func:`verify_cylindrical_fit` never accepts recipe declarations as
  dimensional evidence.

ISO 286 values are expressed as closed limit intervals.  The H7/g6 factory uses
ISO 286-1's standard tolerance-unit formula and the ISO 286 fundamental
upper-deviation formula for a ``g`` shaft.  Values are rounded to whole
micrometres, as the standard tables are.
"""

from __future__ import annotations

import hashlib
import math
import re
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from importlib import import_module
from pathlib import Path
from typing import Any, Literal

from .ports import AssemblyPart
from .provenance import EvidenceScope
from .verdicts import AssemblyVerdict, VerdictStatus

Vec3 = tuple[float, float, float]
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
_ISO_286_DIAMETER_STEPS_MM = (
    (1.0, 3.0),
    (3.0, 6.0),
    (6.0, 10.0),
    (10.0, 18.0),
    (18.0, 30.0),
    (30.0, 50.0),
    (50.0, 80.0),
    (80.0, 120.0),
    (120.0, 180.0),
    (180.0, 250.0),
    (250.0, 315.0),
    (315.0, 400.0),
    (400.0, 500.0),
)


class FitClass(StrEnum):
    """The three physical classes of cylindrical fit."""

    CLEARANCE = "clearance"
    TRANSITION = "transition"
    INTERFERENCE = "interference"


@dataclass(frozen=True, slots=True)
class DiameterLimits:
    """Closed as-produced diameter limits in millimetres."""

    lower_mm: float
    upper_mm: float

    def __post_init__(self) -> None:
        if any(not math.isfinite(value) or value <= 0.0 for value in (self.lower_mm, self.upper_mm)):
            raise ValueError("diameter limits must be finite and positive")
        if self.lower_mm > self.upper_mm:
            raise ValueError("diameter lower limit must not exceed upper limit")

    @property
    def midpoint_mm(self) -> float:
        return (self.lower_mm + self.upper_mm) / 2.0

    def contains(self, value_mm: float, *, measurement_tolerance_mm: float = 1e-6) -> bool:
        if not math.isfinite(value_mm) or measurement_tolerance_mm < 0.0:
            return False
        return (
            self.lower_mm - measurement_tolerance_mm
            <= value_mm
            <= self.upper_mm + measurement_tolerance_mm
        )


@dataclass(frozen=True, slots=True)
class ISO286Fit:
    """A standard-designated hole/shaft fit at one basic size."""

    basic_size_mm: float
    designation: str
    hole_limits: DiameterLimits
    shaft_limits: DiameterLimits
    fit_class: FitClass | str
    standard_basis: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "fit_class", FitClass(self.fit_class))
        if not math.isfinite(self.basic_size_mm) or self.basic_size_mm <= 0.0:
            raise ValueError("fit basic size must be finite and positive")
        if not self.designation or not self.standard_basis:
            raise ValueError("fit designation and standards basis must not be empty")
        actual_class = classify_fit(self.hole_limits, self.shaft_limits)
        if actual_class is not self.fit_class:
            raise ValueError(
                f"{self.designation} limits are {actual_class.value}, not {self.fit_class.value}"
            )

    @property
    def clearance_limits_mm(self) -> tuple[float, float]:
        return (
            self.hole_limits.lower_mm - self.shaft_limits.upper_mm,
            self.hole_limits.upper_mm - self.shaft_limits.lower_mm,
        )


@dataclass(frozen=True, slots=True)
class HostOwnedSizeFact:
    """One basic diameter owned by the assembly host, never by either recipe."""

    id: str
    basic_size_mm: float
    shaft_component_id: str
    shaft_parameter_key: str

    def __post_init__(self) -> None:
        if not all((self.id, self.shaft_component_id, self.shaft_parameter_key)):
            raise ValueError("host-owned size fact identifiers must not be empty")
        if not math.isfinite(self.basic_size_mm) or self.basic_size_mm <= 0.0:
            raise ValueError("host-owned basic size must be finite and positive")


@dataclass(frozen=True, slots=True)
class CylindricalFitRequirement:
    """One running interface derived from a host-owned basic-size fact."""

    id: str
    host_fact_id: str
    hole_component_id: str
    hole_feature_id: str
    shaft_component_id: str
    shaft_feature_id: str
    fit: ISO286Fit
    running_fit_required: bool = True

    def __post_init__(self) -> None:
        identifiers = (
            self.id,
            self.host_fact_id,
            self.hole_component_id,
            self.hole_feature_id,
            self.shaft_component_id,
            self.shaft_feature_id,
        )
        if not all(identifiers):
            raise ValueError("fit requirement identifiers must not be empty")
        if self.hole_component_id == self.shaft_component_id:
            raise ValueError("fit requirement must name two different components")

    @property
    def pair(self) -> tuple[str, str]:
        return (self.hole_component_id, self.shaft_component_id)


class CylinderSelection(StrEnum):
    """Topology-based selection that does not use a declared diameter."""

    LARGEST_RADIUS = "largest_radius"
    SMALLEST_RADIUS = "smallest_radius"
    FARTHEST_ALONG_DIRECTION = "farthest_along_direction"
    FARTHEST_THEN_SMALLEST_RADIUS = "farthest_then_smallest_radius"
    NEAREST_TO_ORIGIN_THEN_SMALLEST_RADIUS = "nearest_to_origin_then_smallest_radius"


class PlaneSelection(StrEnum):
    """Topology-based plane selection that does not use a declared position."""

    LARGEST_AREA = "largest_area"
    SMALLEST_AREA = "smallest_area"
    FARTHEST_ALONG_DIRECTION = "farthest_along_direction"
    NEAREST_TO_ORIGIN = "nearest_to_origin"


@dataclass(frozen=True, slots=True)
class CylindricalFeatureSelector:
    """Identify a cylindrical BREP feature without supplying its diameter."""

    feature_id: str
    role: Literal["shaft", "bore"]
    axis: Vec3
    selection: CylinderSelection | str = CylinderSelection.LARGEST_RADIUS
    offset_direction: Vec3 | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "selection", CylinderSelection(self.selection))
        if not self.feature_id:
            raise ValueError("cylindrical feature id must not be empty")
        if self.role not in {"shaft", "bore"}:
            raise ValueError("cylindrical feature role must be shaft or bore")
        _unit(self.axis, "cylindrical feature axis")
        if self.selection in {
            CylinderSelection.FARTHEST_ALONG_DIRECTION,
            CylinderSelection.FARTHEST_THEN_SMALLEST_RADIUS,
        }:
            if self.offset_direction is None:
                raise ValueError("farthest cylinder selection requires an offset direction")
            _directed_unit(self.offset_direction, "cylindrical feature offset direction")
        elif self.offset_direction is not None:
            raise ValueError("offset direction is only valid for farthest cylinder selection")


@dataclass(frozen=True, slots=True)
class PlanarFeatureSelector:
    """Identify a planar BREP feature without supplying its position or area."""

    feature_id: str
    normal: Vec3
    selection: PlaneSelection | str = PlaneSelection.LARGEST_AREA
    offset_direction: Vec3 | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "selection", PlaneSelection(self.selection))
        if not self.feature_id:
            raise ValueError("planar feature id must not be empty")
        _unit(self.normal, "planar feature normal")
        if self.selection is PlaneSelection.FARTHEST_ALONG_DIRECTION:
            if self.offset_direction is None:
                raise ValueError("farthest plane selection requires an offset direction")
            direction = _directed_unit(
                self.offset_direction,
                "planar feature offset direction",
            )
            if not _parallel(direction, self.normal):
                raise ValueError("plane offset direction must be parallel to its normal")
        elif self.offset_direction is not None:
            raise ValueError("offset direction is only valid for farthest plane selection")


@dataclass(frozen=True, slots=True)
class MeasuredCylindricalFeature:
    """Verifier-authored diameter evidence bound to one imported STEP artifact."""

    component_id: str
    feature_id: str
    role: Literal["shaft", "bore"]
    diameter_mm: float
    artifact_sha256: str
    axis: Vec3
    axis_offset_mm: Vec3
    axial_intervals_mm: tuple[tuple[float, float], ...]
    method: str = "opencascade_imported_step_cylindrical_surface"

    def __post_init__(self) -> None:
        if not self.component_id or not self.feature_id or not self.method:
            raise ValueError("measured cylindrical feature identifiers must not be empty")
        if self.role not in {"shaft", "bore"}:
            raise ValueError("measured cylindrical feature role must be shaft or bore")
        if not math.isfinite(self.diameter_mm) or self.diameter_mm <= 0.0:
            raise ValueError("measured cylindrical diameter must be finite and positive")
        if not _SHA256.fullmatch(self.artifact_sha256):
            raise ValueError("measured cylindrical feature artifact hash is invalid")
        _unit(self.axis, "measured cylindrical feature axis")
        if any(not math.isfinite(value) for value in self.axis_offset_mm):
            raise ValueError("measured cylindrical feature offset must be finite")
        if not self.axial_intervals_mm:
            raise ValueError("measured cylindrical feature requires a bounded axial interval")
        previous_upper: float | None = None
        for lower, upper in self.axial_intervals_mm:
            if not math.isfinite(lower) or not math.isfinite(upper) or lower >= upper:
                raise ValueError("measured cylindrical axial intervals must be finite and non-empty")
            if previous_upper is not None and lower <= previous_upper:
                raise ValueError("measured cylindrical axial intervals must be sorted and disjoint")
            previous_upper = upper


@dataclass(frozen=True, slots=True)
class MeasuredPlanarFeature:
    """Verifier-authored plane evidence bound to one imported STEP artifact."""

    component_id: str
    feature_id: str
    artifact_sha256: str
    normal: Vec3
    point_mm: Vec3
    area_mm2: float
    method: str = "opencascade_imported_step_planar_surface"

    def __post_init__(self) -> None:
        if not self.component_id or not self.feature_id or not self.method:
            raise ValueError("measured planar feature identifiers must not be empty")
        if not _SHA256.fullmatch(self.artifact_sha256):
            raise ValueError("measured planar feature artifact hash is invalid")
        normal = _unit(self.normal, "measured planar feature normal")
        if any(not math.isfinite(value) for value in self.point_mm):
            raise ValueError("measured planar feature point must be finite")
        if not math.isfinite(self.area_mm2) or self.area_mm2 <= 0.0:
            raise ValueError("measured planar feature area must be finite and positive")
        if math.dist(_axis_offset(self.point_mm, normal), (0.0, 0.0, 0.0)) > 1e-7:
            raise ValueError("measured planar feature point must be closest to the origin")


@dataclass(frozen=True, slots=True)
class _BrepCylinder:
    axis: Vec3
    axis_offset_mm: Vec3
    radius_mm: float
    axial_intervals_mm: tuple[tuple[float, float], ...]
    internal: bool


@dataclass(frozen=True, slots=True)
class _BrepPlane:
    normal: Vec3
    point_mm: Vec3
    area_mm2: float


def classify_fit(hole_limits: DiameterLimits, shaft_limits: DiameterLimits) -> FitClass:
    """Classify worst-case material limits, including zero as transition."""

    minimum_clearance = hole_limits.lower_mm - shaft_limits.upper_mm
    maximum_clearance = hole_limits.upper_mm - shaft_limits.lower_mm
    if minimum_clearance > 0.0:
        return FitClass.CLEARANCE
    if maximum_clearance < 0.0:
        return FitClass.INTERFERENCE
    return FitClass.TRANSITION


def _round_micrometres(value: float) -> int:
    return math.floor(value + 0.5) if value >= 0.0 else -math.floor(abs(value) + 0.5)


def _diameter_step(basic_size_mm: float) -> tuple[float, float]:
    if not math.isfinite(basic_size_mm) or not 1.0 <= basic_size_mm <= 500.0:
        raise ValueError("ISO 286 H7/g6 factory supports basic sizes from 1 through 500 mm")
    for index, (lower, upper) in enumerate(_ISO_286_DIAMETER_STEPS_MM):
        if (basic_size_mm > lower or index == 0 and basic_size_mm >= lower) and basic_size_mm <= upper:
            return lower, upper
    raise ValueError("basic size is outside the supported ISO 286 diameter steps")


def iso_286_h7_g6(basic_size_mm: float) -> ISO286Fit:
    """Build an ISO 286 H7/g6 hole-basis running fit.

    ``D`` is the geometric mean of the standard diameter step.  In micrometres,
    ``i = 0.45*cuberoot(D) + 0.001*D``, IT6 is ``10i``, IT7 is ``16i``, and the
    ``g`` shaft upper deviation is ``-2.5*D**0.34``.  Table values are rounded to
    whole micrometres before conversion to millimetres.
    """

    lower_step, upper_step = _diameter_step(basic_size_mm)
    step_mean = math.sqrt(lower_step * upper_step)
    tolerance_unit_um = 0.45 * math.cbrt(step_mean) + 0.001 * step_mean
    it6_um = _round_micrometres(10.0 * tolerance_unit_um)
    it7_um = _round_micrometres(16.0 * tolerance_unit_um)
    shaft_upper_um = _round_micrometres(-2.5 * step_mean**0.34)
    shaft_lower_um = shaft_upper_um - it6_um
    hole_limits = DiameterLimits(basic_size_mm, basic_size_mm + it7_um / 1000.0)
    shaft_limits = DiameterLimits(
        basic_size_mm + shaft_lower_um / 1000.0,
        basic_size_mm + shaft_upper_um / 1000.0,
    )
    return ISO286Fit(
        basic_size_mm=basic_size_mm,
        designation="H7/g6",
        hole_limits=hole_limits,
        shaft_limits=shaft_limits,
        fit_class=FitClass.CLEARANCE,
        standard_basis=(
            "ISO 286-1:2010 hole-basis H7/g6; standard diameter step, "
            "IT6=10i, IT7=16i, g upper deviation=-2.5*D^0.34, rounded to 1 um"
        ),
    )


def _unit(vector: Sequence[float], label: str) -> Vec3:
    if len(vector) != 3:
        raise ValueError(f"{label} must have three coordinates")
    length = math.sqrt(sum(float(value) ** 2 for value in vector))
    if not math.isfinite(length) or length <= 1e-12:
        raise ValueError(f"{label} must be finite and non-zero")
    result = tuple(float(value) / length for value in vector)
    for value in result:
        if abs(value) > 1e-12:
            if value < 0.0:
                result = tuple(-item for item in result)
            break
    return result  # type: ignore[return-value]


def _directed_unit(vector: Sequence[float], label: str) -> Vec3:
    if len(vector) != 3:
        raise ValueError(f"{label} must have three coordinates")
    length = math.sqrt(sum(float(value) ** 2 for value in vector))
    if not math.isfinite(length) or length <= 1e-12:
        raise ValueError(f"{label} must be finite and non-zero")
    return tuple(float(value) / length for value in vector)  # type: ignore[return-value]


def _axis_offset(origin: Sequence[float], axis: Sequence[float]) -> Vec3:
    along = sum(float(origin[index]) * float(axis[index]) for index in range(3))
    return tuple(
        float(origin[index]) - along * float(axis[index]) for index in range(3)
    )  # type: ignore[return-value]


def _parallel(left: Sequence[float], right: Sequence[float]) -> bool:
    return abs(abs(sum(a * b for a, b in zip(left, right))) - 1.0) <= 1e-7


def _artifact_digest(path: Path) -> str:
    before = path.lstat()
    if (
        not stat.S_ISREG(before.st_mode)
        or path.is_symlink()
        or not 0 < before.st_size <= _MAX_ARTIFACT_BYTES
    ):
        raise ValueError("fit artifact must be a bounded regular file")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    after = path.lstat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        raise ValueError("fit artifact changed while it was read")
    return digest


def _import_bound_step(part: AssemblyPart) -> Any:
    if part.artifact_path is None:
        raise ValueError(f"component {part.id} has no STEP artifact path")
    raw_path = Path(part.artifact_path)
    if not raw_path.is_absolute():
        raise ValueError(f"component {part.id} STEP artifact path is not absolute")
    path = raw_path.resolve(strict=True)
    if path != raw_path:
        raise ValueError(f"component {part.id} STEP artifact path traverses a symlink")
    if _artifact_digest(path) != part.artifact_sha256:
        raise ValueError(f"component {part.id} STEP artifact hash does not match")
    cq = import_module("cadquery")
    shape = cq.importers.importStep(str(path)).val()
    solids = shape.Solids()
    if not solids or any(not solid.isValid() for solid in solids):
        raise ValueError(f"component {part.id} STEP artifact has no valid solids")
    if _artifact_digest(path) != part.artifact_sha256:
        raise ValueError(f"component {part.id} STEP artifact changed during import")
    return shape


def _brep_cylinders(shape: Any) -> tuple[_BrepCylinder, ...]:
    top_abs_reversed = getattr(import_module("OCP.TopAbs"), "TopAbs_REVERSED")
    faces = shape.Faces()
    if not isinstance(faces, list) or len(faces) > 10_000:
        raise ValueError("STEP face count is outside the fit-metrology bound")
    cylinders: list[_BrepCylinder] = []
    for face in faces:
        if face.geomType() != "CYLINDER":
            continue
        cylinder = face._geomAdaptor().Cylinder()
        direction = cylinder.Axis().Direction()
        axis = _unit((direction.X(), direction.Y(), direction.Z()), "BREP cylinder axis")
        location = cylinder.Axis().Location()
        radius = float(cylinder.Radius())
        projections = [
            sum(
                float(getattr(vertex.Center(), coordinate)) * axis[index]
                for index, coordinate in enumerate(("x", "y", "z"))
            )
            for vertex in face.Vertices()
        ]
        if (
            not math.isfinite(radius)
            or radius <= 0.0
            or not projections
            or max(projections) - min(projections) <= 1e-9
        ):
            continue
        cylinders.append(
            _BrepCylinder(
                axis=axis,
                axis_offset_mm=_axis_offset(
                    (location.X(), location.Y(), location.Z()), axis
                ),
                radius_mm=radius,
                axial_intervals_mm=((min(projections), max(projections)),),
                internal=face.wrapped.Orientation() == top_abs_reversed,
            )
        )
    return tuple(cylinders)


def _brep_planes(shape: Any) -> tuple[_BrepPlane, ...]:
    faces = shape.Faces()
    if not isinstance(faces, list) or len(faces) > 10_000:
        raise ValueError("STEP face count is outside the planar-metrology bound")
    unique: dict[tuple[int, ...], _BrepPlane] = {}
    for face in faces:
        if face.geomType() != "PLANE":
            continue
        plane = face._geomAdaptor()
        direction = plane.Axis().Direction()
        normal = _unit(
            (direction.X(), direction.Y(), direction.Z()),
            "BREP plane normal",
        )
        location = plane.Location()
        offset = sum(
            value * normal[index]
            for index, value in enumerate(
                (location.X(), location.Y(), location.Z())
            )
        )
        area = float(face.Area())
        if not math.isfinite(offset) or not math.isfinite(area) or area <= 1e-12:
            continue
        point = tuple(offset * value for value in normal)
        key = (
            *(round(value * 1_000_000) for value in normal),
            round(offset * 1_000_000),
        )
        previous = unique.get(key)
        unique[key] = _BrepPlane(
            normal=normal,
            point_mm=point,  # type: ignore[arg-type]
            area_mm2=area + (previous.area_mm2 if previous is not None else 0.0),
        )
    return tuple(unique.values())


def _merge_axial_intervals(
    intervals: Sequence[tuple[float, float]],
) -> tuple[tuple[float, float], ...]:
    merged: list[tuple[float, float]] = []
    for lower, upper in sorted(intervals):
        if not merged or lower > merged[-1][1] + 1e-7:
            merged.append((lower, upper))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], upper))
    return tuple(merged)


def _deduplicated_candidates(
    cylinders: Sequence[_BrepCylinder], selector: CylindricalFeatureSelector
) -> tuple[_BrepCylinder, ...]:
    expected_axis = _unit(selector.axis, "cylindrical feature axis")
    expected_internal = selector.role == "bore"
    unique: dict[tuple[int, ...], _BrepCylinder] = {}
    for cylinder in cylinders:
        if cylinder.internal != expected_internal or not _parallel(cylinder.axis, expected_axis):
            continue
        key = (
            *(round(value * 1_000_000) for value in cylinder.axis_offset_mm),
            round(cylinder.radius_mm * 1_000_000),
        )
        previous = unique.get(key)
        if previous is None:
            unique[key] = cylinder
        else:
            unique[key] = _BrepCylinder(
                axis=previous.axis,
                axis_offset_mm=previous.axis_offset_mm,
                radius_mm=previous.radius_mm,
                axial_intervals_mm=_merge_axial_intervals(
                    (*previous.axial_intervals_mm, *cylinder.axial_intervals_mm)
                ),
                internal=previous.internal,
            )
    return tuple(unique.values())


def measure_cylindrical_feature(
    part: AssemblyPart,
    selector: CylindricalFeatureSelector,
) -> MeasuredCylindricalFeature:
    """Import a hash-bound STEP artifact and measure one cylindrical surface.

    The selector intentionally contains no expected diameter.  A recipe claim can
    guide neither the measured value nor a nearest-diameter search.
    """

    shape = _import_bound_step(part)
    candidates = _deduplicated_candidates(_brep_cylinders(shape), selector)
    if not candidates:
        raise ValueError(
            f"component {part.id} has no {selector.role} cylinder parallel to {selector.axis}"
        )
    direction = (
        _directed_unit(selector.offset_direction, "cylindrical feature offset direction")
        if selector.offset_direction is not None
        else None
    )

    def offset_score(item: _BrepCylinder) -> float:
        assert direction is not None
        return sum(
            value * direction[index] for index, value in enumerate(item.axis_offset_mm)
        )

    if selector.selection in {
        CylinderSelection.FARTHEST_THEN_SMALLEST_RADIUS,
        CylinderSelection.NEAREST_TO_ORIGIN_THEN_SMALLEST_RADIUS,
    }:
        if selector.selection is CylinderSelection.FARTHEST_THEN_SMALLEST_RADIUS:
            target_offset = max(offset_score(item) for item in candidates)
            same_location = tuple(
                item
                for item in candidates
                if abs(offset_score(item) - target_offset) <= 1e-7
            )
        else:
            target_offset = min(math.dist(item.axis_offset_mm, (0.0, 0.0, 0.0)) for item in candidates)
            same_location = tuple(
                item
                for item in candidates
                if abs(math.dist(item.axis_offset_mm, (0.0, 0.0, 0.0)) - target_offset)
                <= 1e-7
            )
        ranked = sorted(same_location, key=lambda item: item.radius_mm)
        selected = ranked[0]
        if len(ranked) > 1 and abs(ranked[0].radius_mm - ranked[1].radius_mm) <= 1e-7:
            raise ValueError(
                f"component {part.id} cylindrical selector {selector.feature_id} is ambiguous"
            )
    else:

        def score(item: _BrepCylinder) -> float:
            if selector.selection is CylinderSelection.LARGEST_RADIUS:
                return item.radius_mm
            if selector.selection is CylinderSelection.SMALLEST_RADIUS:
                return -item.radius_mm
            return offset_score(item)

        ranked = sorted(candidates, key=score, reverse=True)
        selected = ranked[0]
        if len(ranked) > 1 and abs(score(ranked[0]) - score(ranked[1])) <= 1e-7:
            raise ValueError(
                f"component {part.id} cylindrical selector {selector.feature_id} is ambiguous"
            )
    return MeasuredCylindricalFeature(
        component_id=part.id,
        feature_id=selector.feature_id,
        role=selector.role,
        diameter_mm=2.0 * selected.radius_mm,
        artifact_sha256=part.artifact_sha256,
        axis=selected.axis,
        axis_offset_mm=selected.axis_offset_mm,
        axial_intervals_mm=selected.axial_intervals_mm,
    )


def measure_planar_feature(
    part: AssemblyPart,
    selector: PlanarFeatureSelector,
) -> MeasuredPlanarFeature:
    """Import a hash-bound STEP artifact and measure one planar surface.

    The selector supplies orientation and topology ranking only. It intentionally
    contains neither an expected plane position nor a declared surface area.
    """

    shape = _import_bound_step(part)
    expected_normal = _unit(selector.normal, "planar feature normal")
    candidates = tuple(
        plane
        for plane in _brep_planes(shape)
        if _parallel(plane.normal, expected_normal)
    )
    if not candidates:
        raise ValueError(
            f"component {part.id} has no plane parallel to {selector.normal}"
        )
    direction = (
        _directed_unit(selector.offset_direction, "planar feature offset direction")
        if selector.offset_direction is not None
        else None
    )

    def score(item: _BrepPlane) -> float:
        if selector.selection is PlaneSelection.LARGEST_AREA:
            return item.area_mm2
        if selector.selection is PlaneSelection.SMALLEST_AREA:
            return -item.area_mm2
        if selector.selection is PlaneSelection.NEAREST_TO_ORIGIN:
            return -math.dist(item.point_mm, (0.0, 0.0, 0.0))
        assert direction is not None
        return sum(value * direction[index] for index, value in enumerate(item.point_mm))

    ranked = sorted(candidates, key=score, reverse=True)
    selected = ranked[0]
    if len(ranked) > 1 and abs(score(ranked[0]) - score(ranked[1])) <= 1e-7:
        raise ValueError(f"component {part.id} planar selector {selector.feature_id} is ambiguous")
    return MeasuredPlanarFeature(
        component_id=part.id,
        feature_id=selector.feature_id,
        artifact_sha256=part.artifact_sha256,
        normal=selected.normal,
        point_mm=selected.point_mm,
        area_mm2=selected.area_mm2,
    )


def verify_cylindrical_fit(
    requirement: CylindricalFitRequirement,
    hole_evidence: MeasuredCylindricalFeature | None,
    shaft_evidence: MeasuredCylindricalFeature | None,
    *,
    expected_artifact_sha256: Mapping[str, str] | None,
    measurement_tolerance_mm: float = 1e-5,
) -> AssemblyVerdict:
    """Verify a fit from both measured solids, with fail-closed precedence."""

    if not math.isfinite(measurement_tolerance_mm) or measurement_tolerance_mm < 0.0:
        raise ValueError("fit measurement tolerance must be finite and non-negative")
    pair = requirement.pair
    if hole_evidence is None or shaft_evidence is None:
        missing = []
        if hole_evidence is None:
            missing.append(requirement.hole_component_id)
        if shaft_evidence is None:
            missing.append(requirement.shaft_component_id)
        return AssemblyVerdict(
            check_id=f"cylindrical-fit:{requirement.id}",
            category="cylindrical_running_fit",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason=(
                "declared interface dimensions cannot substitute for measured solid evidence; "
                f"missing measurement for {', '.join(missing)}"
            ),
            pair=pair,
            observed={
                "host_fact_id": requirement.host_fact_id,
                "fit_designation": requirement.fit.designation,
            },
            method_class="opencascade_two_artifact_cylindrical_metrology",
            evidence_scope=EvidenceScope.IMPORTED_ARTIFACT,
        )

    problems: list[str] = []
    expected = expected_artifact_sha256 or {}
    evidence_contracts = (
        (
            hole_evidence,
            requirement.hole_component_id,
            requirement.hole_feature_id,
            "bore",
        ),
        (
            shaft_evidence,
            requirement.shaft_component_id,
            requirement.shaft_feature_id,
            "shaft",
        ),
    )
    for evidence, component_id, feature_id, role in evidence_contracts:
        if (
            evidence.component_id != component_id
            or evidence.feature_id != feature_id
            or evidence.role != role
        ):
            problems.append(f"{component_id} evidence names another component, feature, or role")
        expected_hash = expected.get(component_id)
        if expected_hash is None:
            problems.append(f"current artifact hash was not supplied for {component_id}")
        elif evidence.artifact_sha256 != expected_hash:
            problems.append(f"{component_id} evidence is stale for the current artifact")
    if problems:
        return AssemblyVerdict(
            check_id=f"cylindrical-fit:{requirement.id}",
            category="cylindrical_running_fit",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason="; ".join(problems),
            pair=pair,
            observed={
                "host_fact_id": requirement.host_fact_id,
                "fit_designation": requirement.fit.designation,
            },
            method_class="opencascade_two_artifact_cylindrical_metrology",
            evidence_scope=EvidenceScope.IMPORTED_ARTIFACT,
        )

    hole_diameter = hole_evidence.diameter_mm
    shaft_diameter = shaft_evidence.diameter_mm
    clearance = hole_diameter - shaft_diameter
    fit = requirement.fit
    minimum_clearance, maximum_clearance = fit.clearance_limits_mm
    hole_in_zone = fit.hole_limits.contains(
        hole_diameter, measurement_tolerance_mm=measurement_tolerance_mm
    )
    shaft_in_zone = fit.shaft_limits.contains(
        shaft_diameter, measurement_tolerance_mm=measurement_tolerance_mm
    )
    running_class = fit.fit_class is FitClass.CLEARANCE and minimum_clearance > 0.0
    actual_running_clearance = clearance > measurement_tolerance_mm
    wrong_reasons: list[str] = []
    if not hole_in_zone:
        wrong_reasons.append("measured bore is outside its ISO tolerance zone")
    if not shaft_in_zone:
        wrong_reasons.append("measured shaft is outside its ISO tolerance zone")
    if requirement.running_fit_required and not running_class:
        wrong_reasons.append("declared tolerance zones do not guarantee a clearance running fit")
    if requirement.running_fit_required and not actual_running_clearance:
        wrong_reasons.append(
            "measured diameters have no positive running clearance (nominal equality seizes)"
        )
    wrong = bool(wrong_reasons)
    return AssemblyVerdict(
        check_id=f"cylindrical-fit:{requirement.id}",
        category="cylindrical_running_fit",
        status=VerdictStatus.VERIFIED_WRONG if wrong else VerdictStatus.VERIFIED_CORRECT,
        reason=(
            "; ".join(wrong_reasons)
            if wrong
            else "both produced solids measure inside their ISO zones with positive running clearance"
        ),
        pair=pair,
        observed={
            "host_fact_id": requirement.host_fact_id,
            "basic_size_mm": fit.basic_size_mm,
            "fit_designation": fit.designation,
            "fit_class": fit.fit_class.value,
            "standard_basis": fit.standard_basis,
            "measured_hole_diameter_mm": hole_diameter,
            "measured_shaft_diameter_mm": shaft_diameter,
            "measured_clearance_mm": clearance,
            "hole_limits_mm": [fit.hole_limits.lower_mm, fit.hole_limits.upper_mm],
            "shaft_limits_mm": [fit.shaft_limits.lower_mm, fit.shaft_limits.upper_mm],
            "clearance_limits_mm": [minimum_clearance, maximum_clearance],
            "hole_artifact_sha256": hole_evidence.artifact_sha256,
            "shaft_artifact_sha256": shaft_evidence.artifact_sha256,
        },
        method_class="opencascade_two_artifact_cylindrical_metrology",
        evidence_scope=EvidenceScope.IMPORTED_ARTIFACT,
    )


__all__ = [
    "CylinderSelection",
    "CylindricalFeatureSelector",
    "CylindricalFitRequirement",
    "DiameterLimits",
    "FitClass",
    "HostOwnedSizeFact",
    "ISO286Fit",
    "MeasuredCylindricalFeature",
    "MeasuredPlanarFeature",
    "PlanarFeatureSelector",
    "PlaneSelection",
    "classify_fit",
    "iso_286_h7_g6",
    "measure_cylindrical_feature",
    "measure_planar_feature",
    "verify_cylindrical_fit",
]
