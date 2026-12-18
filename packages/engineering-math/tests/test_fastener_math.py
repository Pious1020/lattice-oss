from __future__ import annotations

import pytest

from engineering_math import (
    Length,
    Stress,
    ThreadGeometryUnavailableError,
    ValidationEvidence,
    analyze_thread_engagement,
    thread_tensile_stress_area,
)


# Fastenal, Mechanical Properties Per ISO 898-1, PDF page 2, "Metric Thread
# Stress Areas": M4 x 0.7 -> 8.78 mm^2; M5 x 0.8 -> 14.2 mm^2.
# https://crafter.fastenal.com/static-assets/pdfs/Mechanical_Properties_of_Metric_Fasteners.pdf
@pytest.mark.parametrize(
    ("designation", "published_area_mm2"),
    [("M4x0.7", 8.78), ("M5x0.8", 14.2)],
)
def test_tensile_stress_area_source_published_value(
    designation: str,
    published_area_mm2: float,
) -> None:
    result = thread_tensile_stress_area(designation)

    assert result.tensile_stress_area.square_millimetres == pytest.approx(
        published_area_mm2,
        abs=0.02,
    )
    assert len(result.reference_fact_ids) == 2
    assert {item.validation_evidence for item in result.references} == {
        ValidationEvidence.SOURCE_PUBLISHED_VALUE
    }
    assert result.assumptions


# Combined worked calculation using:
# - the corpus-backed M4 ISO 898 stress area checked above, and
# - NASA RP-1228, printed page 21, P = pi*d_m*F_s*L/3.
# https://ntrs.nasa.gov/api/citations/19900009424/downloads/19900009424.pdf
# M4 x 0.7, bolt yield 640 MPa, mating shear 200 MPa:
# bolt yield = 5618.3818 N; required L = 7.566502 mm.
def test_thread_engagement_worked_from_published_formula_strip_governs() -> None:
    result = analyze_thread_engagement(
        "M4x0.7",
        engagement=Length(6, "mm"),
        bolt_yield_strength=Stress(640, "MPa"),
        mating_material_shear_strength=Stress(200, "MPa"),
    )

    assert result.bolt_yield_load.newtons == pytest.approx(5618.381770765765)
    assert result.internal_thread_strip_load.newtons == pytest.approx(4455.201446043607)
    assert result.minimum_engagement_for_bolt_yield.millimetres == pytest.approx(7.566501993872948)
    assert result.governing_failure == "internal_thread_strip"
    assert any("No preload interaction" in item for item in result.assumptions)
    assert any("safety factor" in item.casefold() for item in result.assumptions)
    assert any("WORKED_FROM_PUBLISHED_FORMULA" in item for item in result.assumptions)
    assert {item.validation_evidence for item in result.references} == {
        ValidationEvidence.SOURCE_PUBLISHED_VALUE,
        ValidationEvidence.WORKED_FROM_PUBLISHED_FORMULA,
    }


def test_thread_engagement_worked_from_published_formula_bolt_yields() -> None:
    result = analyze_thread_engagement(
        "M4x0.7",
        engagement=Length(8, "mm"),
        bolt_yield_strength=Stress(640, "MPa"),
        mating_material_shear_strength=Stress(200, "MPa"),
    )

    assert result.internal_thread_strip_load.newtons == pytest.approx(5940.268594724809)
    assert result.governing_failure == "bolt_yield"
    assert result.references[1].validation_evidence is (
        ValidationEvidence.WORKED_FROM_PUBLISHED_FORMULA
    )


def test_thread_calculation_refuses_designation_without_basic_geometry() -> None:
    with pytest.raises(ThreadGeometryUnavailableError, match="Refusing to extrapolate"):
        thread_tensile_stress_area("1/4-20")


def test_thread_calculation_refuses_unvalidated_standard_system() -> None:
    with pytest.raises(ThreadGeometryUnavailableError, match="not ISO metric"):
        thread_tensile_stress_area("0.19-24 UNC")


def test_thread_engagement_requires_explicit_quantity_types() -> None:
    with pytest.raises(TypeError, match="engagement must be Length"):
        analyze_thread_engagement(
            "M4x0.7",
            engagement=6,  # type: ignore[arg-type]
            bolt_yield_strength=Stress(640, "MPa"),
            mating_material_shear_strength=Stress(200, "MPa"),
        )


def test_thread_engagement_refuses_nonpositive_physical_inputs() -> None:
    with pytest.raises(ValueError, match="engagement must be greater than zero"):
        analyze_thread_engagement(
            "M4x0.7",
            engagement=Length(0, "mm"),
            bolt_yield_strength=Stress(640, "MPa"),
            mating_material_shear_strength=Stress(200, "MPa"),
        )
