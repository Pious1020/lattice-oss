from __future__ import annotations

import pytest

from engineering_math import (
    ElasticModulus,
    Length,
    ShearModulus,
    Torque,
    ValidationEvidence,
    solid_round_shaft_torsion,
)


# AmesWeb worked example: T=7000 N*m and d=50 mm gives J=613,592.312 mm^4
# and nominal maximum shear stress=285.206 MPa on the smaller solid section.
# https://amesweb.info/Torsion/Torsion-Circular-Shaft-Problem.aspx
def test_solid_shaft_stress_source_published_value() -> None:
    result = solid_round_shaft_torsion(
        diameter=Length(50, "mm"),
        length=Length(1, "m"),
        torque=Torque(7000, "N*m"),
        shear_modulus=ShearModulus(80, "GPa"),
    )

    assert result.polar_moment.millimetres_to_fourth == pytest.approx(
        613_592.312,
        abs=0.01,
    )
    assert result.maximum_shear_stress.megapascals == pytest.approx(285.206, abs=0.001)
    assert any("No keyway" in item for item in result.assumptions)
    assert any("safety factor" in item for item in result.assumptions)
    assert {item.validation_evidence for item in result.references} == {
        ValidationEvidence.SOURCE_PUBLISHED_VALUE
    }


# MechContent Example 1: d=40 mm, L=1 m, T=100 N*m, G=24 GPa,
# J=251,327 mm^4 and theta is published as 0.016 rad (rounded).
# https://mechcontent.com/angle-of-twist/
def test_solid_shaft_twist_source_published_value() -> None:
    result = solid_round_shaft_torsion(
        diameter=Length(40, "mm"),
        length=Length(1, "m"),
        torque=Torque(100, "N*m"),
        shear_modulus=ShearModulus(24, "GPa"),
    )

    assert result.polar_moment.millimetres_to_fourth == pytest.approx(251_327.412, abs=0.001)
    assert result.angle_of_twist.radians == pytest.approx(0.01657863990540576)
    assert result.angle_of_twist.radians == pytest.approx(0.016, abs=0.001)
    assert {item.validation_evidence for item in result.references} == {
        ValidationEvidence.SOURCE_PUBLISHED_VALUE
    }


def test_torsion_rejects_modulus_dimension_mismatch() -> None:
    with pytest.raises(TypeError, match="shear_modulus must be ShearModulus"):
        solid_round_shaft_torsion(
            diameter=Length(40, "mm"),
            length=Length(1, "m"),
            torque=Torque(100, "N*m"),
            shear_modulus=ElasticModulus(24, "GPa"),  # type: ignore[arg-type]
        )


def test_torsion_rejects_nonpositive_diameter() -> None:
    with pytest.raises(ValueError, match="diameter must be greater than zero"):
        solid_round_shaft_torsion(
            diameter=Length(0, "mm"),
            length=Length(1, "m"),
            torque=Torque(100, "N*m"),
            shear_modulus=ShearModulus(24, "GPa"),
        )
