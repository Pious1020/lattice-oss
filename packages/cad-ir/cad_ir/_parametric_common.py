"""Shared, dependency-free primitives for the parametric CAD IR.

This module is intentionally private.  Public records live in :mod:`cad_ir.sketch`
and :mod:`cad_ir.parametric`, while the validation rules here keep their stable-ID
and canonical-JSON contracts identical.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

STABLE_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.:/-]{0,127}$")
DEFAULT_TOLERANCE = 1e-9


class FrozenModel(BaseModel):
    """Strict immutable base for versioned parametric records."""

    model_config = ConfigDict(extra="forbid", frozen=True)


_LENGTH_TO_MM = {
    "um": 0.001,
    "mm": 1.0,
    "cm": 10.0,
    "m": 1000.0,
    "in": 25.4,
    "ft": 304.8,
}
_ANGLE_TO_DEG = {"deg": 1.0, "rad": 180.0 / math.pi, "turn": 360.0}


class UnitValue(FrozenModel):
    """A canonical mm/degree value with lossless original-unit provenance."""

    dimension: Literal["length", "angle"]
    value: float
    unit: Literal["mm", "deg"]
    original_value: float
    original_unit: str
    conversion_factor: float

    @field_validator("value", "original_value", "conversion_factor", mode="before")
    @classmethod
    def _finite_numbers(cls, value: float) -> float:
        return finite_float(value, label="unit value")

    @model_validator(mode="after")
    def _consistent(self) -> "UnitValue":
        expected_unit = "mm" if self.dimension == "length" else "deg"
        if self.unit != expected_unit:
            raise ValueError(
                f"{self.dimension} values must use canonical unit {expected_unit!r}"
            )
        expected_value = self.original_value * self.conversion_factor
        scale = max(1.0, abs(self.value), abs(expected_value))
        if abs(self.value - expected_value) > DEFAULT_TOLERANCE * scale:
            raise ValueError("canonical value does not match original-unit provenance")
        return self

    @classmethod
    def length(cls, value: float, unit: str = "mm") -> "UnitValue":
        normalized = unit.strip().lower()
        if normalized not in _LENGTH_TO_MM:
            raise ValueError(f"unsupported length unit {unit!r}")
        original = finite_float(value, label="length")
        factor = _LENGTH_TO_MM[normalized]
        return cls(
            dimension="length",
            value=original * factor,
            unit="mm",
            original_value=original,
            original_unit=normalized,
            conversion_factor=factor,
        )

    @classmethod
    def angle(cls, value: float, unit: str = "deg") -> "UnitValue":
        normalized = unit.strip().lower()
        if normalized not in _ANGLE_TO_DEG:
            raise ValueError(f"unsupported angle unit {unit!r}")
        original = finite_float(value, label="angle")
        factor = _ANGLE_TO_DEG[normalized]
        return cls(
            dimension="angle",
            value=original * factor,
            unit="deg",
            original_value=original,
            original_unit=normalized,
            conversion_factor=factor,
        )


def validate_stable_id(value: str, *, label: str = "id") -> str:
    """Validate a bounded, portable identifier used as a persistent reference."""

    if not isinstance(value, str) or not STABLE_ID_PATTERN.fullmatch(value):
        raise ValueError(
            f"{label} must match {STABLE_ID_PATTERN.pattern!r}; got {value!r}"
        )
    return value


def finite_float(value: float, *, label: str) -> float:
    """Return a finite float and reject booleans and non-numeric values."""

    if isinstance(value, bool):
        raise ValueError(f"{label} must be a finite number")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a finite number") from exc
    if not math.isfinite(result):
        raise ValueError(f"{label} must be a finite number")
    return result


def canonical_data(value: Any) -> Any:
    """Convert a supported object into deterministic, JSON-safe data.

    Mappings are sorted by their string keys.  Lists/tuples retain their order
    because sequence order can be semantically meaningful (for example spline
    control points and loft profiles).
    """

    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise ValueError("canonical mappings require string keys")
        return {key: canonical_data(value[key]) for key in sorted(value)}
    if isinstance(value, (list, tuple)):
        return [canonical_data(item) for item in value]
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("canonical JSON does not permit non-finite numbers")
        # JSON has a single numeric type.  Normalize signed zero so hashes do not
        # depend on the direction from which a geometric calculation approached 0.
        return 0.0 if value == 0 else value
    raise ValueError(f"unsupported canonical value type: {type(value).__name__}")


def canonical_json(value: Any) -> str:
    """Serialize with one repository-independent canonical JSON convention."""

    return json.dumps(
        canonical_data(value),
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def as_float_tuple(
    value: Sequence[float],
    *,
    size: int,
    label: str,
) -> tuple[float, ...]:
    """Validate a fixed-size numeric vector."""

    if isinstance(value, (str, bytes)) or len(value) != size:
        raise ValueError(f"{label} must contain exactly {size} numbers")
    return tuple(
        finite_float(component, label=f"{label}[{index}]")
        for index, component in enumerate(value)
    )
