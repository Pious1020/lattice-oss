from __future__ import annotations

import importlib

from dfma import DesignInput, PartInput, Status, evaluate
from engineering_math import ThreadGeometryUnavailableError


def _threaded_part(designation: str, engagement_mm: float = 6.0) -> PartInput:
    return PartInput(
        "fastener",
        is_fastener=True,
        fastener_type=designation,
        thread_engagement_mm=engagement_mm,
        bolt_yield_strength_mpa=640.0,
        mating_material_shear_strength_mpa=200.0,
    )


def test_thread_engagement_calls_engineering_math_and_preserves_evidence() -> None:
    result = evaluate(DesignInput(parts=(_threaded_part("M4"),)))

    finding = result.by_rule("thread_engagement:fastener")
    assert finding is not None
    assert finding.status is Status.WARNING
    assert finding.evidence["designation"] == "M4x0.7"
    assert finding.evidence["governing_failure"] == "internal_thread_strip"
    assert finding.evidence["provided_engagement_mm"] == 6.0
    assert finding.evidence["minimum_engagement_for_bolt_yield_mm"] > 6.0
    assert finding.evidence["authoritative"] is False
    assert finding.evidence["weak_validation_evidence"] is True
    assert "WORKED_FROM_PUBLISHED_FORMULA" in finding.evidence["validation_evidence"]
    assert finding.evidence["reference_fact_ids"]


def test_formula_backed_positive_result_is_not_presented_as_authoritative() -> None:
    result = evaluate(DesignInput(parts=(_threaded_part("M4", 8.0),)))

    finding = result.by_rule("thread_engagement:fastener")
    assert finding is not None
    assert finding.status is Status.NOT_EVALUATED
    assert finding.evidence["governing_failure"] == "bolt_yield"
    assert finding.evidence["weak_validation_evidence"] is True
    assert finding.evidence["authoritative"] is False


def test_thread_engagement_propagates_missing_corpus_geometry_without_default() -> None:
    result = evaluate(DesignInput(parts=(_threaded_part("1/4-20"),)))

    finding = result.by_rule("thread_engagement:fastener")
    assert finding is not None
    assert finding.status is Status.UNAVAILABLE
    assert finding.evidence["fallback_used"] is False
    assert finding.evidence["error_type"] == "ThreadGeometryUnavailableError"
    assert "Refusing to extrapolate" in finding.message


def test_removing_engineering_math_visibly_breaks_the_consumer(monkeypatch) -> None:
    evaluator = importlib.import_module("dfma.evaluator")

    def unavailable(*args, **kwargs):
        raise ThreadGeometryUnavailableError("engineering math dependency removed")

    monkeypatch.setattr(evaluator, "analyze_thread_engagement", unavailable)
    result = evaluate(DesignInput(parts=(_threaded_part("M4"),)))

    finding = result.by_rule("thread_engagement:fastener")
    assert finding is not None
    assert finding.status is Status.UNAVAILABLE
    assert finding.evidence["fallback_used"] is False
    assert "engineering math dependency removed" in finding.message
