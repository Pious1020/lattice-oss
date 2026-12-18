"""Fail-closed length normalization for CAD intake boundaries.

OpenCascade/CadQuery geometry is evaluated in millimetres.  Callers must name
the source unit once; passing an already-normalized value back through this
boundary is treated as a double-conversion error instead of silently scaling
it again.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


CANONICAL_LENGTH_UNIT = "mm"
UNIT_NORMALIZATION_VERSION = "lattice-length-intake/v1"
_FACTORS_TO_MM = {
    "mm": 1.0,
    "millimeter": 1.0,
    "millimeters": 1.0,
    "in": 25.4,
    "inch": 25.4,
    "inches": 25.4,
    "cm": 10.0,
    "m": 1000.0,
    "um": 0.001,
}


class UnitNormalizationError(ValueError):
    """A length has missing, ambiguous, invalid, or repeated normalization."""


@dataclass(frozen=True, slots=True)
class NormalizedLength:
    """One source length converted exactly once into canonical millimetres."""

    source_value: float
    source_unit: str
    value_mm: float
    conversion_factor_to_mm: float
    intake_id: str
    conversion_count: int = 1
    method_version: str = UNIT_NORMALIZATION_VERSION

    def to_dict(self) -> dict[str, object]:
        return {
            "source_value": self.source_value,
            "source_unit": self.source_unit,
            "value_mm": self.value_mm,
            "canonical_unit": CANONICAL_LENGTH_UNIT,
            "conversion_factor_to_mm": self.conversion_factor_to_mm,
            "conversion_count": self.conversion_count,
            "intake_id": self.intake_id,
            "method_version": self.method_version,
        }


def normalize_length(
    value: int | float | NormalizedLength,
    *,
    unit: str | None,
    intake_id: str,
) -> NormalizedLength:
    """Normalize one explicitly-unit-bearing finite length exactly once."""

    if isinstance(value, NormalizedLength):
        raise UnitNormalizationError(
            "length is already normalized; refusing a second conversion"
        )
    if type(value) not in {int, float} or not math.isfinite(float(value)):
        raise UnitNormalizationError("length must be a finite built-in number")
    if type(unit) is not str or not unit.strip():
        raise UnitNormalizationError("length unit is required; unitless values are rejected")
    if type(intake_id) is not str or not intake_id.strip():
        raise UnitNormalizationError("intake_id must be a non-empty string")
    canonical_source_unit = unit.strip().casefold()
    factor = _FACTORS_TO_MM.get(canonical_source_unit)
    if factor is None:
        raise UnitNormalizationError(f"unsupported length unit {unit!r}")
    source_value = float(value)
    value_mm = source_value * factor
    if not math.isfinite(value_mm) or abs(value_mm) > 2_000_000.0:
        raise UnitNormalizationError("normalized length is outside the CAD coordinate bound")
    return NormalizedLength(
        source_value=source_value,
        source_unit=canonical_source_unit,
        value_mm=value_mm,
        conversion_factor_to_mm=factor,
        intake_id=intake_id.strip(),
    )


def normalize_tolerance(
    value: int | float | NormalizedLength,
    *,
    unit: str | None,
    intake_id: str,
    nominal_mm: float | None = None,
) -> NormalizedLength:
    """Normalize a non-negative tolerance and reject dimension-swallowing errors."""

    normalized = normalize_length(value, unit=unit, intake_id=intake_id)
    if normalized.value_mm < 0.0:
        raise UnitNormalizationError("tolerance must be non-negative")
    if nominal_mm is not None:
        if (
            type(nominal_mm) not in {int, float}
            or not math.isfinite(float(nominal_mm))
            or float(nominal_mm) <= 0.0
        ):
            raise UnitNormalizationError("nominal_mm must be positive and finite")
        if normalized.value_mm >= float(nominal_mm):
            raise UnitNormalizationError(
                "tolerance must be smaller than the positive nominal dimension"
            )
    return normalized


def verify_normalized_length(value: NormalizedLength) -> None:
    """Recompute provenance and reject forged/double-converted records."""

    if type(value) is not NormalizedLength or value.conversion_count != 1:
        raise UnitNormalizationError("length conversion_count must be exactly one")
    factor = _FACTORS_TO_MM.get(value.source_unit)
    if factor is None or factor != value.conversion_factor_to_mm:
        raise UnitNormalizationError("length conversion provenance is unsupported")
    recomputed = value.source_value * factor
    if not math.isclose(recomputed, value.value_mm, rel_tol=0.0, abs_tol=1e-12):
        raise UnitNormalizationError("normalized length does not match source provenance")


__all__ = [
    "CANONICAL_LENGTH_UNIT",
    "NormalizedLength",
    "UNIT_NORMALIZATION_VERSION",
    "UnitNormalizationError",
    "normalize_length",
    "normalize_tolerance",
    "verify_normalized_length",
]
