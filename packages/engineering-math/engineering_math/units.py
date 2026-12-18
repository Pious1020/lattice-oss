"""Explicit engineering quantities with runtime dimensional separation.

Every quantity requires a numeric value and a unit token. Calculations accept
these types rather than unit-implied floats and normalize internally to SI.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


def _finite(value: float, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} value must be a real number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{label} value must be finite")
    return result


def _convert(value: float, unit: str, factors: dict[str, float], label: str) -> float:
    number = _finite(value, label)
    if unit not in factors:
        raise ValueError(f"unsupported {label} unit {unit!r}; expected one of {sorted(factors)}")
    return number * factors[unit]


@dataclass(frozen=True, slots=True)
class Length:
    value: float
    unit: str

    @property
    def metres(self) -> float:
        return _convert(self.value, self.unit, {"m": 1.0, "mm": 1e-3, "in": 0.0254}, "length")

    @property
    def millimetres(self) -> float:
        return self.metres * 1e3

    @classmethod
    def from_metres(cls, value: float) -> Length:
        return cls(_finite(value, "length"), "m")


@dataclass(frozen=True, slots=True)
class SignedLength:
    value: float
    unit: str

    @property
    def metres(self) -> float:
        return _convert(
            self.value,
            self.unit,
            {"m": 1.0, "mm": 1e-3, "in": 0.0254},
            "signed length",
        )

    @property
    def millimetres(self) -> float:
        return self.metres * 1e3

    @classmethod
    def from_metres(cls, value: float) -> SignedLength:
        return cls(_finite(value, "signed length"), "m")


@dataclass(frozen=True, slots=True)
class Force:
    value: float
    unit: str

    @property
    def newtons(self) -> float:
        return _convert(self.value, self.unit, {"N": 1.0, "kN": 1e3}, "force")

    @classmethod
    def from_newtons(cls, value: float) -> Force:
        return cls(_finite(value, "force"), "N")


@dataclass(frozen=True, slots=True)
class LineLoad:
    value: float
    unit: str

    @property
    def newtons_per_metre(self) -> float:
        return _convert(
            self.value,
            self.unit,
            {"N/m": 1.0, "kN/m": 1e3, "N/mm": 1e3},
            "line load",
        )


@dataclass(frozen=True, slots=True)
class Stress:
    value: float
    unit: str

    @property
    def pascals(self) -> float:
        return _convert(
            self.value,
            self.unit,
            {"Pa": 1.0, "MPa": 1e6, "GPa": 1e9},
            "stress",
        )

    @property
    def megapascals(self) -> float:
        return self.pascals / 1e6

    @classmethod
    def from_pascals(cls, value: float) -> Stress:
        return cls(_finite(value, "stress"), "Pa")


@dataclass(frozen=True, slots=True)
class ElasticModulus:
    value: float
    unit: str

    @property
    def pascals(self) -> float:
        return _convert(
            self.value,
            self.unit,
            {"Pa": 1.0, "MPa": 1e6, "GPa": 1e9},
            "elastic modulus",
        )


@dataclass(frozen=True, slots=True)
class ShearModulus:
    value: float
    unit: str

    @property
    def pascals(self) -> float:
        return _convert(
            self.value,
            self.unit,
            {"Pa": 1.0, "MPa": 1e6, "GPa": 1e9},
            "shear modulus",
        )


@dataclass(frozen=True, slots=True)
class Torque:
    value: float
    unit: str

    @property
    def newton_metres(self) -> float:
        return _convert(self.value, self.unit, {"N*m": 1.0, "N*mm": 1e-3}, "torque")


@dataclass(frozen=True, slots=True)
class Moment:
    value: float
    unit: str

    @property
    def newton_metres(self) -> float:
        return _convert(self.value, self.unit, {"N*m": 1.0, "N*mm": 1e-3}, "moment")

    @classmethod
    def from_newton_metres(cls, value: float) -> Moment:
        return cls(_finite(value, "moment"), "N*m")


@dataclass(frozen=True, slots=True)
class Area:
    value: float
    unit: str

    @property
    def square_metres(self) -> float:
        return _convert(
            self.value,
            self.unit,
            {"m^2": 1.0, "mm^2": 1e-6, "in^2": 0.0254**2},
            "area",
        )

    @property
    def square_millimetres(self) -> float:
        return self.square_metres * 1e6

    @classmethod
    def from_square_metres(cls, value: float) -> Area:
        return cls(_finite(value, "area"), "m^2")


@dataclass(frozen=True, slots=True)
class SecondMomentOfArea:
    value: float
    unit: str

    @property
    def metres_to_fourth(self) -> float:
        return _convert(
            self.value,
            self.unit,
            {"m^4": 1.0, "mm^4": 1e-12, "in^4": 0.0254**4},
            "second moment of area",
        )

    @property
    def millimetres_to_fourth(self) -> float:
        return self.metres_to_fourth * 1e12

    @classmethod
    def from_metres_to_fourth(cls, value: float) -> SecondMomentOfArea:
        return cls(_finite(value, "second moment of area"), "m^4")


@dataclass(frozen=True, slots=True)
class PolarMomentOfArea:
    value: float
    unit: str

    @property
    def metres_to_fourth(self) -> float:
        return _convert(
            self.value,
            self.unit,
            {"m^4": 1.0, "mm^4": 1e-12, "in^4": 0.0254**4},
            "polar moment of area",
        )

    @property
    def millimetres_to_fourth(self) -> float:
        return self.metres_to_fourth * 1e12

    @classmethod
    def from_metres_to_fourth(cls, value: float) -> PolarMomentOfArea:
        return cls(_finite(value, "polar moment of area"), "m^4")


@dataclass(frozen=True, slots=True)
class Angle:
    value: float
    unit: str

    @property
    def radians(self) -> float:
        return _convert(self.value, self.unit, {"rad": 1.0, "deg": math.pi / 180.0}, "angle")

    @property
    def degrees(self) -> float:
        return self.radians * 180.0 / math.pi

    @classmethod
    def from_radians(cls, value: float) -> Angle:
        return cls(_finite(value, "angle"), "rad")


__all__ = [
    "Angle",
    "Area",
    "ElasticModulus",
    "Force",
    "Length",
    "LineLoad",
    "Moment",
    "PolarMomentOfArea",
    "SecondMomentOfArea",
    "ShearModulus",
    "SignedLength",
    "Stress",
    "Torque",
]
