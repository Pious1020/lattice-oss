"""Validated torsion calculations for solid circular shafts."""

from __future__ import annotations

import math
from dataclasses import dataclass

from .contracts import FormulaReference, ValidationEvidence, require_positive, require_type
from .units import Angle, Length, PolarMomentOfArea, ShearModulus, Stress, Torque

_AMES_SOLID_SHAFT = FormulaReference(
    title="Torsion of Circular Shaft Example",
    url="https://amesweb.info/Torsion/Torsion-Circular-Shaft-Problem.aspx",
    locator="7000 N*m worked example, 50 mm solid shaft section",
    validation_evidence=ValidationEvidence.SOURCE_PUBLISHED_VALUE,
)
_ANGLE_OF_TWIST = FormulaReference(
    title="Angle of Twist: Definition, Formula, Units, Examples",
    url="https://mechcontent.com/angle-of-twist/",
    locator="Example 1: 40 mm aluminum shaft, 100 N*m, 1 m, 24 GPa",
    validation_evidence=ValidationEvidence.SOURCE_PUBLISHED_VALUE,
)


@dataclass(frozen=True, slots=True)
class ShaftTorsionResult:
    polar_moment: PolarMomentOfArea
    maximum_shear_stress: Stress
    angle_of_twist: Angle
    assumptions: tuple[str, ...]
    references: tuple[FormulaReference, ...]


def solid_round_shaft_torsion(
    *,
    diameter: Length,
    length: Length,
    torque: Torque,
    shear_modulus: ShearModulus,
) -> ShaftTorsionResult:
    """Return ``J``, surface shear stress, and twist for a solid round shaft."""

    require_type(diameter, Length, "diameter")
    require_type(length, Length, "length")
    require_type(torque, Torque, "torque")
    require_type(shear_modulus, ShearModulus, "shear_modulus")
    diameter_m = require_positive(diameter.metres, "diameter")
    length_m = require_positive(length.metres, "length")
    torque_nm = require_positive(torque.newton_metres, "torque")
    modulus_pa = require_positive(shear_modulus.pascals, "shear modulus")
    polar_moment = math.pi * diameter_m**4 / 32.0
    radius = diameter_m / 2.0
    stress = torque_nm * radius / polar_moment
    twist = torque_nm * length_m / (modulus_pa * polar_moment)
    return ShaftTorsionResult(
        polar_moment=PolarMomentOfArea.from_metres_to_fourth(polar_moment),
        maximum_shear_stress=Stress.from_pascals(stress),
        angle_of_twist=Angle.from_radians(twist),
        assumptions=(
            "Linear-elastic Saint-Venant torsion of a homogeneous solid circular shaft.",
            "Static, constant torque and constant cross-section over the stated length.",
            "Small twist with no warping restraint.",
            "No keyway, shoulder, notch, stress concentration, fatigue, or safety factor.",
        ),
        references=(_AMES_SOLID_SHAFT, _ANGLE_OF_TWIST),
    )


__all__ = ["ShaftTorsionResult", "solid_round_shaft_torsion"]
