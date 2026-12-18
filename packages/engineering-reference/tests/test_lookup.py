from __future__ import annotations

import pytest

from engineering_reference import (
    EngineeringReferenceCorpus,
    MalformedThreadDesignationError,
    ReferenceDataNotInCorpusError,
    ThreadDesignationNotInCorpusError,
    corpus_coverage,
    lookup_clearance_hole,
    lookup_tapped_hole,
    lookup_thread,
    resolve_thread_designation,
)


def test_real_corpus_coverage_is_exact_and_candidate_only() -> None:
    coverage = corpus_coverage()

    assert coverage.fact_count == 408
    assert dict(coverage.category_counts) == {
        "clearance_hole": 5,
        "tapped_hole": 5,
        "thread_geometry_basic": 305,
        "thread_limits": 93,
    }
    assert len(coverage.thread_geometry_designations) == 61
    assert len(coverage.thread_limit_designations) == 11
    assert coverage.clearance_hole_designations == (
        "M2.5x0.45",
        "M2x0.4",
        "M3x0.5",
        "M4x0.7",
        "M5x0.8",
    )
    assert coverage.tapped_hole_designations == (
        "M2.5x0.45",
        "M2x0.4",
        "M3x0.5",
        "M4x0.7",
        "M5x0.8",
    )
    assert coverage.statuses == ("candidate",)
    assert coverage.status_policy == "candidate_only_no_auto_promotion"
    assert len(coverage.corpus_sha256) == 64


def test_metric_short_and_full_designations_resolve_to_same_exact_geometry() -> None:
    short = lookup_thread("M4")
    full = lookup_thread("M4x0.7")

    assert resolve_thread_designation("M4") == "M4x0.7"
    assert short.designation == full.designation == "M4x0.7"
    assert short.standard_system == "iso_metric"
    assert short.candidate_only is True
    assert set(short.geometry_by_quantity) == {
        "external_minor_diameter",
        "internal_minor_diameter",
        "major_diameter",
        "pitch",
        "pitch_diameter",
    }
    assert short.geometry_by_quantity["major_diameter"].value == 4.0
    assert short.geometry_by_quantity["pitch"].value == 0.7
    assert short.geometry_by_quantity["pitch"].status == "candidate"
    assert short.available_fit_classes == ("6H", "6g")
    assert len(short.limits_for("6H")) == 5


def test_unified_fraction_resolves_without_nearest_neighbour_guess() -> None:
    limited = lookup_thread("1/4-20")
    basic = lookup_thread("1/4-28")

    assert limited.designation == "0.25-20 UNC"
    assert limited.standard_system == "unified_inch"
    assert limited.basic_geometry == ()
    assert len(limited.limits) == 8
    assert limited.available_fit_classes == ("2A", "2B")
    assert basic.designation == "0.25-28 UNF"
    assert len(basic.basic_geometry) == 5
    assert basic.geometry_by_quantity["major_diameter"].value == 0.25
    assert basic.geometry_by_quantity["pitch"].value == pytest.approx(1.0 / 28.0)


def test_clearance_and_tapped_holes_return_candidate_provenance() -> None:
    clearance = lookup_clearance_hole("M4", fit_class="medium")
    tapped = lookup_tapped_hole("M4x0.7", fit_class="nominal")

    assert clearance.designation == tapped.designation == "M4x0.7"
    assert clearance.diameter == 4.5
    assert clearance.units == "mm"
    assert clearance.candidate_only is True
    assert clearance.fact.quantity == "clearance_diameter_medium"
    assert tapped.diameter == 3.3
    assert tapped.units == "mm"
    assert tapped.candidate_only is True
    assert tapped.fact.quantity == "tap_drill_diameter_nominal"
    assert tapped.fact.citation["governing_standard"]
    assert tapped.fact.citation["document_citation"]["document_sha256"]
    assert tapped.fact.to_dict()["status"] == "candidate"


def test_valid_out_of_corpus_designations_are_explicit_misses() -> None:
    corpus = EngineeringReferenceCorpus.load()

    with pytest.raises(ThreadDesignationNotInCorpusError, match="M6.*not in corpus"):
        corpus.lookup_thread("M6")
    with pytest.raises(
        ThreadDesignationNotInCorpusError,
        match="M4x0.75.*not in corpus",
    ):
        corpus.lookup_thread("M4x0.75")
    with pytest.raises(
        ThreadDesignationNotInCorpusError,
        match="1/4-32.*not in corpus",
    ):
        corpus.lookup_thread("1/4-32")


def test_malformed_designation_is_not_treated_as_a_corpus_miss() -> None:
    with pytest.raises(MalformedThreadDesignationError, match="malformed"):
        lookup_thread("M4x")
    with pytest.raises(MalformedThreadDesignationError, match="surrounding whitespace"):
        lookup_thread(" M4")


def test_unavailable_hole_fit_and_category_are_explicit() -> None:
    with pytest.raises(ReferenceDataNotInCorpusError, match="available fit class: medium"):
        lookup_clearance_hole("M4", fit_class="close")
    with pytest.raises(ReferenceDataNotInCorpusError, match="available fit class: nominal"):
        lookup_tapped_hole("M4", fit_class="6H")
    with pytest.raises(ReferenceDataNotInCorpusError, match="not in corpus"):
        lookup_clearance_hole("1/4-20", fit_class="medium")
