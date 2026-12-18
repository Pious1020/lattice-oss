"""Validated static-stress request contracts in millimetre/Newton/MPa units."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .artifacts import EngineeringBoundaryError, validate_artifact_id, validate_sha256


class StaticStressInputError(EngineeringBoundaryError):
    """The requested analysis is incomplete, ambiguous, or outside bounds."""


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise StaticStressInputError(f"{label} must be an object")
    return value


def _only(value: Mapping[str, Any], allowed: set[str], label: str) -> None:
    extra = set(value) - allowed
    if extra:
        raise StaticStressInputError(f"{label} has unsupported fields: {sorted(extra)!r}")


def _text(value: Any, label: str, *, maximum: int = 120) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise StaticStressInputError(f"{label} must be bounded non-empty text")
    return value


def _number(
    value: Any,
    label: str,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StaticStressInputError(f"{label} must be numeric")
    result = float(value)
    if not math.isfinite(result):
        raise StaticStressInputError(f"{label} must be finite")
    if minimum is not None and result < minimum:
        raise StaticStressInputError(f"{label} is below its minimum")
    if maximum is not None and result > maximum:
        raise StaticStressInputError(f"{label} exceeds its maximum")
    return result


def _integer(value: Any, label: str, *, minimum: int, maximum: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not minimum <= value <= maximum
    ):
        raise StaticStressInputError(f"{label} must be an integer in {minimum}..{maximum}")
    return value


def _vector3(value: Any, label: str, *, magnitude_max: float) -> tuple[float, float, float]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) != 3:
        raise StaticStressInputError(f"{label} must have three components")
    result = tuple(_number(item, f"{label}[{index}]") for index, item in enumerate(value))
    if math.sqrt(sum(item * item for item in result)) > magnitude_max:
        raise StaticStressInputError(f"{label} exceeds its magnitude bound")
    return result[0], result[1], result[2]


@dataclass(frozen=True)
class Material:
    name: str
    elastic_modulus_mpa: float
    poisson_ratio: float
    yield_strength_mpa: float | None
    density_kg_m3: float | None

    @classmethod
    def from_mapping(cls, value: Any) -> Material:
        raw = _mapping(value, "material")
        _only(
            raw,
            {
                "name",
                "elastic_modulus_mpa",
                "poisson_ratio",
                "yield_strength_mpa",
                "density_kg_m3",
            },
            "material",
        )
        yield_strength = raw.get("yield_strength_mpa")
        density = raw.get("density_kg_m3")
        return cls(
            name=_text(raw.get("name"), "material.name"),
            elastic_modulus_mpa=_number(
                raw.get("elastic_modulus_mpa"),
                "material.elastic_modulus_mpa",
                minimum=1e-6,
                maximum=1e9,
            ),
            poisson_ratio=_number(
                raw.get("poisson_ratio"),
                "material.poisson_ratio",
                minimum=0.0,
                maximum=0.4999,
            ),
            yield_strength_mpa=(
                None
                if yield_strength is None
                else _number(
                    yield_strength,
                    "material.yield_strength_mpa",
                    minimum=1e-9,
                    maximum=1e9,
                )
            ),
            density_kg_m3=(
                None
                if density is None
                else _number(
                    density,
                    "material.density_kg_m3",
                    minimum=1e-12,
                    maximum=1e7,
                )
            ),
        )


@dataclass(frozen=True)
class SurfaceSelector:
    """Stable geometric predicate with an explicit expected cardinality."""

    kind: str
    axis: str | None
    value_mm: float | None
    tolerance_mm: float
    minimum_mm: tuple[float, float, float] | None
    maximum_mm: tuple[float, float, float] | None
    expected_min_faces: int
    expected_max_faces: int

    @classmethod
    def from_mapping(cls, value: Any, label: str) -> SurfaceSelector:
        raw = _mapping(value, label)
        _only(
            raw,
            {
                "kind",
                "axis",
                "value_mm",
                "tolerance_mm",
                "minimum_mm",
                "maximum_mm",
                "expected_min_faces",
                "expected_max_faces",
            },
            label,
        )
        kind = _text(raw.get("kind"), f"{label}.kind", maximum=16)
        expected_min = _integer(
            raw.get("expected_min_faces"),
            f"{label}.expected_min_faces",
            minimum=1,
            maximum=1_000_000,
        )
        expected_max = _integer(
            raw.get("expected_max_faces"),
            f"{label}.expected_max_faces",
            minimum=expected_min,
            maximum=1_000_000,
        )
        if kind == "plane":
            axis = _text(raw.get("axis"), f"{label}.axis", maximum=1)
            if axis not in {"x", "y", "z"}:
                raise StaticStressInputError(f"{label}.axis must be x, y, or z")
            if "minimum_mm" in raw or "maximum_mm" in raw:
                raise StaticStressInputError(f"{label} plane selector cannot contain box bounds")
            return cls(
                kind=kind,
                axis=axis,
                value_mm=_number(raw.get("value_mm"), f"{label}.value_mm"),
                tolerance_mm=_number(
                    raw.get("tolerance_mm", 1e-5),
                    f"{label}.tolerance_mm",
                    minimum=1e-12,
                    maximum=1e3,
                ),
                minimum_mm=None,
                maximum_mm=None,
                expected_min_faces=expected_min,
                expected_max_faces=expected_max,
            )
        if kind != "box":
            raise StaticStressInputError(f"{label}.kind must be plane or box")
        if "axis" in raw or "value_mm" in raw:
            raise StaticStressInputError(f"{label} box selector cannot contain plane fields")
        minimum = _vector3(raw.get("minimum_mm"), f"{label}.minimum_mm", magnitude_max=1e9)
        maximum = _vector3(raw.get("maximum_mm"), f"{label}.maximum_mm", magnitude_max=1e9)
        if any(maximum[index] < minimum[index] for index in range(3)):
            raise StaticStressInputError(f"{label} box maximum must not be below minimum")
        return cls(
            kind=kind,
            axis=None,
            value_mm=None,
            tolerance_mm=_number(
                raw.get("tolerance_mm", 1e-5),
                f"{label}.tolerance_mm",
                minimum=0.0,
                maximum=1e3,
            ),
            minimum_mm=minimum,
            maximum_mm=maximum,
            expected_min_faces=expected_min,
            expected_max_faces=expected_max,
        )

    def matches(self, point: tuple[float, float, float]) -> bool:
        if self.kind == "plane":
            assert self.axis is not None and self.value_mm is not None
            coordinate = point[{"x": 0, "y": 1, "z": 2}[self.axis]]
            return abs(coordinate - self.value_mm) <= self.tolerance_mm
        assert self.minimum_mm is not None and self.maximum_mm is not None
        return all(
            self.minimum_mm[index] - self.tolerance_mm
            <= point[index]
            <= self.maximum_mm[index] + self.tolerance_mm
            for index in range(3)
        )


@dataclass(frozen=True)
class Constraint:
    kind: str
    selector: SurfaceSelector
    components_mm: tuple[float | None, float | None, float | None]

    @classmethod
    def from_mapping(cls, value: Any, index: int) -> Constraint:
        label = f"constraints[{index}]"
        raw = _mapping(value, label)
        _only(raw, {"kind", "selector", "components_mm"}, label)
        kind = _text(raw.get("kind"), f"{label}.kind", maximum=16)
        selector = SurfaceSelector.from_mapping(raw.get("selector"), f"{label}.selector")
        if kind == "fixed":
            if "components_mm" in raw:
                raise StaticStressInputError(f"{label} fixed constraint has no components")
            return cls(kind=kind, selector=selector, components_mm=(0.0, 0.0, 0.0))
        if kind != "displacement":
            raise StaticStressInputError(f"{label}.kind must be fixed or displacement")
        components = _mapping(raw.get("components_mm"), f"{label}.components_mm")
        _only(components, {"x", "y", "z"}, f"{label}.components_mm")
        parsed = tuple(
            None
            if axis not in components
            else _number(components[axis], f"{label}.components_mm.{axis}")
            for axis in ("x", "y", "z")
        )
        if all(item is None for item in parsed):
            raise StaticStressInputError(f"{label} constrains no displacement component")
        return cls(kind=kind, selector=selector, components_mm=parsed)


@dataclass(frozen=True)
class Load:
    kind: str
    selector: SurfaceSelector | None
    vector: tuple[float, float, float] | None
    pressure_mpa: float | None

    @classmethod
    def from_mapping(cls, value: Any, index: int) -> Load:
        label = f"loads[{index}]"
        raw = _mapping(value, label)
        _only(raw, {"kind", "selector", "vector", "pressure_mpa"}, label)
        kind = _text(raw.get("kind"), f"{label}.kind", maximum=16)
        if kind == "gravity":
            if "selector" in raw or "pressure_mpa" in raw:
                raise StaticStressInputError(f"{label} gravity load must be global")
            return cls(
                kind=kind,
                selector=None,
                vector=_vector3(raw.get("vector"), f"{label}.vector", magnitude_max=1e7),
                pressure_mpa=None,
            )
        selector = SurfaceSelector.from_mapping(raw.get("selector"), f"{label}.selector")
        if kind == "force":
            if "pressure_mpa" in raw:
                raise StaticStressInputError(f"{label} force cannot contain pressure")
            return cls(
                kind=kind,
                selector=selector,
                vector=_vector3(raw.get("vector"), f"{label}.vector", magnitude_max=1e12),
                pressure_mpa=None,
            )
        if kind == "pressure":
            if "vector" in raw:
                raise StaticStressInputError(f"{label} pressure cannot contain a vector")
            return cls(
                kind=kind,
                selector=selector,
                vector=None,
                pressure_mpa=_number(
                    raw.get("pressure_mpa"),
                    f"{label}.pressure_mpa",
                    minimum=0.0,
                    maximum=1e9,
                ),
            )
        raise StaticStressInputError(f"{label}.kind must be force, pressure, or gravity")


@dataclass(frozen=True)
class MeshSettings:
    maximum_element_size_mm: float
    minimum_quality: float
    maximum_nodes: int

    @classmethod
    def from_mapping(cls, value: Any) -> MeshSettings:
        raw = _mapping(value, "mesh")
        _only(raw, {"maximum_element_size_mm", "minimum_quality", "maximum_nodes"}, "mesh")
        return cls(
            maximum_element_size_mm=_number(
                raw.get("maximum_element_size_mm"),
                "mesh.maximum_element_size_mm",
                minimum=1e-6,
                maximum=1e9,
            ),
            minimum_quality=_number(
                raw.get("minimum_quality", 0.01),
                "mesh.minimum_quality",
                minimum=0.0,
                maximum=1.0,
            ),
            maximum_nodes=_integer(
                raw.get("maximum_nodes", 500_000),
                "mesh.maximum_nodes",
                minimum=4,
                maximum=2_000_000,
            ),
        )


@dataclass(frozen=True)
class StaticStressRequest:
    geometry_artifact_id: str
    geometry_artifact_sha256: str
    material: Material
    constraints: tuple[Constraint, ...]
    loads: tuple[Load, ...]
    mesh: MeshSettings

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> StaticStressRequest:
        raw = _mapping(value, "static stress request")
        _only(
            raw,
            {
                "geometry_artifact_id",
                "geometry_artifact_sha256",
                "material",
                "constraints",
                "loads",
                "mesh",
            },
            "request",
        )
        constraints = raw.get("constraints")
        loads = raw.get("loads")
        if not isinstance(constraints, list) or not 1 <= len(constraints) <= 32:
            raise StaticStressInputError("constraints must contain 1..32 entries")
        if not isinstance(loads, list) or not 1 <= len(loads) <= 64:
            raise StaticStressInputError("loads must contain 1..64 entries")
        parsed_loads = tuple(Load.from_mapping(item, index) for index, item in enumerate(loads))
        material = Material.from_mapping(raw.get("material"))
        if any(load.kind == "gravity" for load in parsed_loads) and material.density_kg_m3 is None:
            raise StaticStressInputError("gravity requires an explicit material density")
        return cls(
            geometry_artifact_id=validate_artifact_id(raw.get("geometry_artifact_id")),
            geometry_artifact_sha256=validate_sha256(raw.get("geometry_artifact_sha256")),
            material=material,
            constraints=tuple(
                Constraint.from_mapping(item, index) for index, item in enumerate(constraints)
            ),
            loads=parsed_loads,
            mesh=MeshSettings.from_mapping(raw.get("mesh")),
        )
