from __future__ import annotations

import math

import pytest

from engineering_math import (
    ElasticModulus,
    Force,
    Length,
    LineLoad,
    SecondMomentOfArea,
    Stress,
    ValidationEvidence,
    cantilever_tip_point_load,
    cantilever_uniform_load,
    circular_section,
    rectangular_section,
    simply_supported_center_point_load,
    simply_supported_uniform_load,
)


# CalcResource Example 2: 0.50 m wide x 0.30 m deep rectangle has
# I=1.125e-3 m^4; rotating it gives I=3.125e-3 m^4.
# https://calcresource.com/statics-simple-beam-deflections.html
def test_rectangular_section_source_published_value() -> None:
    shallow = rectangular_section(width=Length(0.50, "m"), depth=Length(0.30, "m"))
    deep = rectangular_section(width=Length(0.30, "m"), depth=Length(0.50, "m"))

    assert shallow.second_moment.metres_to_fourth == pytest.approx(1.125e-3)
    assert deep.second_moment.metres_to_fourth == pytest.approx(3.125e-3)
    assert shallow.references[0].validation_evidence is (ValidationEvidence.SOURCE_PUBLISHED_VALUE)
    assert shallow.assumptions


# CalcResource gives I=pi*d^4/64 for a solid circle.
# https://calcresource.com/moment-of-inertia-circle.html
def test_circular_section_worked_from_published_formula() -> None:
    result = circular_section(diameter=Length(100, "mm"))

    assert result.second_moment.millimetres_to_fourth == pytest.approx(math.pi * 100**4 / 64)
    assert result.references[0].validation_evidence is (
        ValidationEvidence.WORKED_FROM_PUBLISHED_FORMULA
    )
    assert any("WORKED_FROM_PUBLISHED_FORMULA" in item for item in result.assumptions)


# CalcResource Example 2: L=10 m, w=25 kN/m, E=30 GPa; published maximum
# deflections are 0.096 m for I=1.125e-3 m^4 and 0.035 m for I=3.125e-3 m^4.
# https://calcresource.com/statics-simple-beam-deflections.html
@pytest.mark.parametrize(
    ("inertia", "published_deflection_m"),
    [(1.125e-3, 0.096), (3.125e-3, 0.035)],
)
def test_simply_supported_udl_published_deflection_with_formula_worked_outputs(
    inertia: float,
    published_deflection_m: float,
) -> None:
    result = simply_supported_uniform_load(
        span=Length(10, "m"),
        load=LineLoad(25, "kN/m"),
        elastic_modulus=ElasticModulus(30, "GPa"),
        second_moment=SecondMomentOfArea(inertia, "m^4"),
    )

    assert result.left_reaction.newtons == pytest.approx(125_000)
    assert result.right_reaction is not None
    assert result.right_reaction.newtons == pytest.approx(125_000)
    assert result.maximum_moment.newton_metres == pytest.approx(312_500)
    assert result.maximum_deflection.metres == pytest.approx(
        published_deflection_m,
        abs=0.001,
    )
    assert any("no local stress concentration" in item.casefold() for item in result.assumptions)
    assert any("WORKED_FROM_PUBLISHED_FORMULA" in item for item in result.assumptions)
    assert {item.validation_evidence for item in result.references} == {
        ValidationEvidence.SOURCE_PUBLISHED_VALUE,
        ValidationEvidence.WORKED_FROM_PUBLISHED_FORMULA,
    }


# CalcResource center-point case: R_A=R_B=P/2, Mmax=PL/4,
# delta=PL^3/(48EI).
# https://calcresource.com/statics-simple-beam-deflections.html
def test_simply_supported_center_point_worked_from_published_formula() -> None:
    result = simply_supported_center_point_load(
        span=Length(4, "m"),
        load=Force(10, "kN"),
        elastic_modulus=ElasticModulus(200, "GPa"),
        second_moment=SecondMomentOfArea(8e-6, "m^4"),
    )

    assert result.left_reaction.newtons == pytest.approx(5_000)
    assert result.right_reaction is not None
    assert result.right_reaction.newtons == pytest.approx(5_000)
    assert result.maximum_moment.newton_metres == pytest.approx(10_000)
    assert result.maximum_deflection.millimetres == pytest.approx(8.333333333333334)
    assert result.references[0].validation_evidence is (
        ValidationEvidence.WORKED_FROM_PUBLISHED_FORMULA
    )
    assert any("WORKED_FROM_PUBLISHED_FORMULA" in item for item in result.assumptions)


# CalcResource cantilever tip-load case: R=P, Mmax=PL, delta=PL^3/(3EI).
# https://calcresource.com/statics-cantilever-beam.html
def test_cantilever_tip_point_worked_from_published_formula() -> None:
    result = cantilever_tip_point_load(
        span=Length(2, "m"),
        load=Force(1, "kN"),
        elastic_modulus=ElasticModulus(200, "GPa"),
        second_moment=SecondMomentOfArea(1e-5, "m^4"),
    )

    assert result.left_reaction.newtons == pytest.approx(1_000)
    assert result.right_reaction is None
    assert result.maximum_moment.newton_metres == pytest.approx(2_000)
    assert result.maximum_deflection.millimetres == pytest.approx(1.3333333333333333)
    assert result.references[0].validation_evidence is (
        ValidationEvidence.WORKED_FROM_PUBLISHED_FORMULA
    )
    assert any("WORKED_FROM_PUBLISHED_FORMULA" in item for item in result.assumptions)


# CalcResource cantilever UDL case: R=wL, Mmax=wL^2/2, delta=wL^4/(8EI).
# https://calcresource.com/statics-cantilever-beam.html
def test_cantilever_uniform_load_worked_from_published_formula() -> None:
    result = cantilever_uniform_load(
        span=Length(2, "m"),
        load=LineLoad(0.5, "kN/m"),
        elastic_modulus=ElasticModulus(200, "GPa"),
        second_moment=SecondMomentOfArea(1e-5, "m^4"),
    )

    assert result.left_reaction.newtons == pytest.approx(1_000)
    assert result.maximum_moment.newton_metres == pytest.approx(1_000)
    assert result.maximum_deflection.millimetres == pytest.approx(0.5)
    assert result.references[0].validation_evidence is (
        ValidationEvidence.WORKED_FROM_PUBLISHED_FORMULA
    )
    assert any("WORKED_FROM_PUBLISHED_FORMULA" in item for item in result.assumptions)


def test_beam_inputs_reject_unit_type_confusion() -> None:
    with pytest.raises(TypeError, match="elastic_modulus must be ElasticModulus"):
        simply_supported_center_point_load(
            span=Length(1, "m"),
            load=Force(1, "kN"),
            elastic_modulus=Stress(200, "GPa"),  # type: ignore[arg-type]
            second_moment=SecondMomentOfArea(1e-6, "m^4"),
        )


def test_beam_inputs_reject_zero_span() -> None:
    with pytest.raises(ValueError, match="span must be greater than zero"):
        cantilever_tip_point_load(
            span=Length(0, "m"),
            load=Force(1, "kN"),
            elastic_modulus=ElasticModulus(200, "GPa"),
            second_moment=SecondMomentOfArea(1e-6, "m^4"),
        )
