from __future__ import annotations

import json
from pathlib import Path

import pytest

from engineering_reference.build import build_corpus
from engineering_reference.sources import PINS, data_dir
from engineering_reference.vendor import SourceIntegrityError, verify_all, verify_source


@pytest.fixture(scope="module")
def report() -> dict[str, object]:
    return build_corpus()


def test_vendored_page_ranges_match_sha256_pins() -> None:
    verified = verify_all()

    assert len(verified) == 4
    assert {item.verified_sha256 for item in verified} == {
        pin.expected_sha256 for pin in PINS
    }
    assert all(item.pin.license_basis == "us_government_work_public_domain" for item in verified)


def test_pin_mismatch_fails_loudly(tmp_path: Path) -> None:
    pin = PINS[0]
    references = tmp_path / "references"
    references.mkdir()
    (references / pin.vendored_file).write_bytes(b"not the pinned PDF")

    with pytest.raises(SourceIntegrityError, match="sha256 mismatch"):
        verify_source(pin, base_dir=tmp_path)


def test_build_reports_yield_quarantine_and_hardware_audit(
    report: dict[str, object],
) -> None:
    corpus = report["corpus"]
    assert isinstance(corpus, dict)
    assert corpus["candidate_fact_count"] == 408
    assert corpus["conflict_count"] == 0
    assert corpus["automatic_promotion"] is False

    coverage = report["table_coverage"]
    assert isinstance(coverage, list)
    assert sum(item["admitted_rows"] for item in coverage) == 77
    assert sum(item["quarantined_rows"] for item in coverage) == 21

    quarantine = report["quarantine"]
    assert isinstance(quarantine, dict)
    assert quarantine["record_count"] == 3
    for relative_path in quarantine["files"]:
        assert (data_dir() / relative_path).is_file()

    audit = report["hardware_json_audit"]
    assert isinstance(audit, dict)
    assert audit["checked_values"] == 10
    assert audit["mismatch_count"] == 0
    assert audit["mismatches"] == []
    assert audit["mutation_performed"] is False


def test_every_fact_is_candidate_applicable_and_dual_provenanced(
    report: dict[str, object],
) -> None:
    del report
    payload = json.loads((data_dir() / "CORPUS.json").read_text(encoding="utf-8"))
    facts = payload["facts"]

    assert len(facts) == 408
    assert payload["status_policy"] == "candidate_only_no_auto_promotion"
    assert payload["conflicts"] == []
    assert {fact["status"] for fact in facts} == {"candidate"}
    assert all(fact["applicability"] for fact in facts)
    assert all(fact["citation"]["governing_standard"] for fact in facts)
    assert all(fact["citation"]["source_designation"] for fact in facts)
    assert all(
        fact["citation"]["document_citation"]["document_sha256"]
        == fact["citation"]["document_citation"]["document_sha256"].lower()
        for fact in facts
    )
    assert all(fact["independent_check"]["passed"] is True for fact in facts)


def test_class_fit_hazards_are_explicit_in_applicability(
    report: dict[str, object],
) -> None:
    del report
    payload = json.loads((data_dir() / "CORPUS.json").read_text(encoding="utf-8"))
    facts = payload["facts"]
    metric_geometry = [
        fact
        for fact in facts
        if fact["standard_system"] == "iso_metric"
        and fact["category"] == "thread_geometry_basic"
    ]
    metric_limits = [
        fact
        for fact in facts
        if fact["standard_system"] == "iso_metric"
        and fact["category"] == "thread_limits"
    ]
    unified_limits = [
        fact
        for fact in facts
        if fact["standard_system"] == "unified_inch"
        and fact["category"] == "thread_limits"
    ]

    assert metric_geometry
    assert all(
        "6H" in fact["applicability"] and "6g" in fact["applicability"]
        for fact in metric_geometry
    )
    assert all("final limits" in fact["applicability"] for fact in metric_geometry)
    assert len(metric_limits) == 45
    assert all(
        "6H" in fact["applicability"] or "6g" in fact["applicability"]
        for fact in metric_limits
    )
    assert unified_limits
    assert all(
        "2A" in fact["applicability"] or "2B" in fact["applicability"]
        for fact in unified_limits
    )
