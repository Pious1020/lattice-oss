"""Tests for the broken-input suite (U41).

Every BROKEN_CASES entry must be handled gracefully: either
design_state.integrity.check_integrity catches it before any run, or
DesignRunController.execute() returns RunState.FAILED with at least one hard
failure. No case may raise.
"""

from __future__ import annotations

from evals.broken import BROKEN_CASES, run_broken_case


def test_broken_cases_registry_shape():
    assert len(BROKEN_CASES) == 3
    ids = {c["id"] for c in BROKEN_CASES}
    assert len(ids) == 3  # unique ids
    for case in BROKEN_CASES:
        assert case["kind"] in ("contradictory", "impossible", "ambiguous")
        assert callable(case["entities_builder"])


def test_all_broken_cases_graceful_and_detected():
    for case in BROKEN_CASES:
        result = run_broken_case(case)
        assert result["id"] == case["id"]
        assert result["graceful"] is True, (
            f"case {case['id']!r} was NOT handled gracefully: {result.get('error')}"
        )
        assert result["detected_by"], f"case {case['id']!r} reported no detection"


def test_edge_distance_case_detected_by_edge_distance_check():
    case = next(c for c in BROKEN_CASES if c["id"] == "broken-edge-distance")
    result = run_broken_case(case)
    assert result["graceful"] is True
    assert "chk-edge-distance" in result["detected_by"]


def test_bbox_envelope_case_detected_by_bbox_check():
    case = next(c for c in BROKEN_CASES if c["id"] == "broken-bbox-envelope")
    result = run_broken_case(case)
    assert result["graceful"] is True
    assert "chk-bbox" in result["detected_by"]


def test_missing_interface_case_detected_by_integrity_before_any_run():
    case = next(c for c in BROKEN_CASES if c["id"] == "broken-fastener-integrity")
    result = run_broken_case(case)
    assert result["graceful"] is True
    assert any(d.startswith("integrity:") for d in result["detected_by"])


def test_run_broken_case_never_raises_for_each_case():
    # Explicit smoke test that the harness itself (not just BROKEN_CASES) never
    # raises — the whole point of this suite is to catch that failure mode.
    for case in BROKEN_CASES:
        try:
            run_broken_case(case)
        except Exception as exc:  # pragma: no cover - this is the bug we hunt
            raise AssertionError(f"run_broken_case raised for {case['id']!r}: {exc}") from exc
