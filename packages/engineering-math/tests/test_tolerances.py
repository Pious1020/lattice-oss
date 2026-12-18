from __future__ import annotations

import pytest

from engineering_math import (
    Length,
    StatisticalTerm,
    ValidationEvidence,
    WorstCaseTerm,
    rss_stack,
    worst_case_stack,
)


# Accendo Reliability worked example: five 25 mm +/-0.1 mm plates produce
# 125 mm +/-0.5 mm, with limits 124.5 mm and 125.5 mm.
# https://accendoreliability.com/worst-case-tolerance-analysis/
def test_worst_case_stack_source_published_value() -> None:
    result = worst_case_stack(
        [WorstCaseTerm(Length(25, "mm"), Length(0.1, "mm")) for _ in range(5)]
    )

    assert result.nominal.millimetres == pytest.approx(125)
    assert result.bilateral_tolerance.millimetres == pytest.approx(0.5)
    assert result.minimum.millimetres == pytest.approx(124.5)
    assert result.maximum.millimetres == pytest.approx(125.5)
    assert result.references[0].validation_evidence is (ValidationEvidence.SOURCE_PUBLISHED_VALUE)
    assert result.assumptions


# Accendo Reliability RSS worked example: five 25 mm plates, each with
# sigma=0.33 mm, produce combined sigma=0.7379 mm and 3 sigma=2.2137 mm.
# https://accendoreliability.com/root-sum-squared-tolerance-analysis-method/
def test_rss_stack_source_published_value() -> None:
    result = rss_stack([StatisticalTerm(Length(25, "mm"), Length(0.33, "mm")) for _ in range(5)])

    assert result.nominal.millimetres == pytest.approx(125)
    assert result.standard_deviation.millimetres == pytest.approx(0.7379, abs=0.0001)
    assert 3 * result.standard_deviation.millimetres == pytest.approx(2.2137, abs=0.0001)
    assert any("one standard deviation" in item for item in result.assumptions)
    assert any("No safety factor" in item for item in result.assumptions)
    assert result.references[0].validation_evidence is (ValidationEvidence.SOURCE_PUBLISHED_VALUE)


def test_linear_stack_honors_signed_dimension_direction() -> None:
    result = worst_case_stack(
        [
            WorstCaseTerm(Length(30, "mm"), Length(0.2, "mm"), 1),
            WorstCaseTerm(Length(10, "mm"), Length(0.1, "mm"), -1),
        ]
    )

    assert result.nominal.millimetres == pytest.approx(20)
    assert result.bilateral_tolerance.millimetres == pytest.approx(0.3)


def test_tolerance_stack_refuses_empty_input() -> None:
    with pytest.raises(ValueError, match="at least one term"):
        worst_case_stack([])


def test_tolerance_stack_refuses_invalid_direction() -> None:
    with pytest.raises(ValueError, match="direction must be exactly 1 or -1"):
        worst_case_stack(
            [
                WorstCaseTerm(
                    Length(25, "mm"),
                    Length(0.1, "mm"),
                    0,  # type: ignore[arg-type]
                )
            ]
        )


def test_tolerance_stack_refuses_negative_tolerance() -> None:
    with pytest.raises(ValueError, match="bilateral tolerance must not be negative"):
        worst_case_stack([WorstCaseTerm(Length(25, "mm"), Length(-0.1, "mm"))])
