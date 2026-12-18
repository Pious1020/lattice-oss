"""Tests for the north-star requirement-trace KPI contract.

Covers:
- compute_requirement_trace_kpi logic with mock entities and validation results
- integration with KpiRecord and serialization
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals.kpi import KpiRecord, compute_requirement_trace_kpi


def _setup_mock_run_dir(
    tmp_path: Path,
    requirements: list[dict],
    validation_results: list[dict],
) -> Path:
    run_dir = tmp_path / "mock_run"
    entities_dir = run_dir / "state" / "entities"
    entities_dir.mkdir(parents=True, exist_ok=True)

    for req in requirements:
        req_path = entities_dir / f"{req['id']}.json"
        req_path.write_text(json.dumps(req) + "\n")

    for vr in validation_results:
        # Generate an id if not present
        vr_id = vr.get("id", f"vr-{len(list(entities_dir.glob('*.json')))}")
        vr_path = entities_dir / f"{vr_id}.json"
        vr_path.write_text(json.dumps(vr) + "\n")

    return run_dir


def test_empty_or_missing_directory_returns_default_kpi(tmp_path):
    kpi = compute_requirement_trace_kpi(tmp_path / "nonexistent_run")
    assert kpi == {
        "total_active_requirements": 0,
        "covered_requirements": 0,
        "coverage_rate": None,
    }


def test_no_requirements_in_directory_returns_default_kpi(tmp_path):
    run_dir = _setup_mock_run_dir(tmp_path, [], [{"check": "some-other-check", "status": "pass"}])
    kpi = compute_requirement_trace_kpi(run_dir)
    assert kpi == {
        "total_active_requirements": 0,
        "covered_requirements": 0,
        "coverage_rate": None,
    }


def test_inactive_requirements_ignored(tmp_path):
    reqs = [
        {
            "id": "req-auto-1",
            "type": "requirement",
            "status": "superseded",
            "verified_by": ["check-1"],
        },
        {
            "id": "req-auto-2",
            "type": "requirement",
            "status": "rejected",
            "verified_by": ["check-2"],
        },
    ]
    run_dir = _setup_mock_run_dir(
        tmp_path,
        reqs,
        [
            {
                "id": "vr-1",
                "type": "validation_result",
                "check": "chk-requirement-coverage",
                "target": {"requirement": "req-auto-1"},
                "status": "pass",
            }
        ],
    )
    kpi = compute_requirement_trace_kpi(run_dir)
    assert kpi == {
        "total_active_requirements": 0,
        "covered_requirements": 0,
        "coverage_rate": None,
    }


def test_requirements_without_verified_by_ignored(tmp_path):
    reqs = [
        {
            "id": "req-auto-1",
            "type": "requirement",
            "status": "active",
            "verified_by": [],
        }
    ]
    run_dir = _setup_mock_run_dir(tmp_path, reqs, [])
    kpi = compute_requirement_trace_kpi(run_dir)
    assert kpi == {
        "total_active_requirements": 0,
        "covered_requirements": 0,
        "coverage_rate": None,
    }


def test_requirement_coverage_success(tmp_path):
    # Setup two requirements, both covered by chk-requirement-coverage passing results
    reqs = [
        {
            "id": "req-auto-1",
            "type": "requirement",
            "status": "active",
            "verified_by": ["chk-usb-c"],
        },
        {
            "id": "req-auto-2",
            "type": "requirement",
            "status": "active",
            "verified_by": ["chk-standoffs"],
        },
    ]
    vrs = [
        {
            "id": "vr-1",
            "type": "validation_result",
            "check": "chk-requirement-coverage",
            "target": {"requirement": "req-auto-1"},
            "status": "pass",
        },
        {
            "id": "vr-2",
            "type": "validation_result",
            "check": "chk-requirement-coverage",
            "target": {"requirement": "req-auto-2"},
            "status": "pass",
        },
    ]
    run_dir = _setup_mock_run_dir(tmp_path, reqs, vrs)
    kpi = compute_requirement_trace_kpi(run_dir)
    assert kpi == {
        "total_active_requirements": 2,
        "covered_requirements": 2,
        "coverage_rate": 1.0,
    }


def test_requirement_coverage_partial(tmp_path):
    # Setup three requirements, one covered, one failed, one not checked
    reqs = [
        {
            "id": "req-auto-1",
            "type": "requirement",
            "status": "active",
            "verified_by": ["chk-usb-c"],
        },
        {
            "id": "req-auto-2",
            "type": "requirement",
            "status": "active",
            "verified_by": ["chk-standoffs"],
        },
        {
            "id": "req-auto-3",
            "type": "requirement",
            "status": "active",
            "verified_by": ["chk-lid"],
        },
    ]
    vrs = [
        {
            "id": "vr-1",
            "type": "validation_result",
            "check": "chk-requirement-coverage",
            "target": {"requirement": "req-auto-1"},
            "status": "pass",
        },
        {
            "id": "vr-2",
            "type": "validation_result",
            "check": "chk-requirement-coverage",
            "target": {"requirement": "req-auto-2"},
            "status": "fail",
        },
        # req-auto-3 has no validation result at all
    ]
    run_dir = _setup_mock_run_dir(tmp_path, reqs, vrs)
    kpi = compute_requirement_trace_kpi(run_dir)
    assert kpi == {
        "total_active_requirements": 3,
        "covered_requirements": 1,
        "coverage_rate": pytest.approx(0.333, abs=1e-3),
    }


def test_kpi_record_serialization_with_requirement_trace():
    req_trace = {
        "total_active_requirements": 5,
        "covered_requirements": 4,
        "coverage_rate": 0.8,
    }
    kpi = KpiRecord(
        benchmark="north-star-enclosure",
        passed=True,
        state="PACKAGED",
        checks={"pass": 4, "fail": 1},
        attempts=1,
        repairs=0,
        wall_s=5.678,
        requirement_trace=req_trace,
    )
    serialized = kpi.to_dict()
    assert serialized["requirement_trace"] == req_trace
    assert serialized["benchmark"] == "north-star-enclosure"
    assert serialized["wall_s"] == 5.678
