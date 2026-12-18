from __future__ import annotations

from validator.checks import CheckContext
from validator.checks_postconditions import chk_postconditions


def test_hole_center_tolerance_pass():
    ctx = CheckContext(facts={
        "hole_probes": [
            {"id": "ifc-holes-0", "clear": True, "has_wall": True, "center": [10.0, 20.0, 0.0]},
            {"id": "ifc-holes-1", "clear": True, "has_wall": True, "center": [10.0, 40.0, 0.0]},
        ],
    })
    pcs = [
        {
            "kind": "hole_center_tolerance",
            "feature": "feat-h0",
            "interface": "ifc-holes-0",
            "center": [10.05, 20.0, 0.0],
            "tolerance_mm": 0.1,
        }
    ]
    results = chk_postconditions(ctx, pcs)
    assert len(results) == 1
    assert results[0].status == "pass"
    assert results[0].severity == "hard"
    assert results[0].check == "chk-postconditions"


def test_hole_center_tolerance_fail_out_of_tolerance():
    ctx = CheckContext(facts={
        "hole_probes": [
            {"id": "ifc-holes-0", "clear": True, "has_wall": True, "center": [10.0, 20.0, 0.0]},
        ],
    })
    pcs = [
        {
            "kind": "hole_center_tolerance",
            "feature": "feat-h0",
            "interface": "ifc-holes-0",
            "center": [10.2, 20.0, 0.0],
            "tolerance_mm": 0.1,
        }
    ]
    results = chk_postconditions(ctx, pcs)
    assert len(results) == 1
    assert results[0].status == "fail"
    assert "center out of tolerance" in results[0].message


def test_hole_center_tolerance_fail_no_probe():
    ctx = CheckContext(facts={"hole_probes": []})
    pcs = [
        {
            "kind": "hole_center_tolerance",
            "feature": "feat-h0",
            "interface": "ifc-holes-0",
            "center": [10.0, 20.0, 0.0],
            "tolerance_mm": 0.1,
        }
    ]
    results = chk_postconditions(ctx, pcs)
    assert len(results) == 1
    assert results[0].status == "fail"
    assert "no probe result found" in results[0].message


def test_hole_center_tolerance_fail_missing_center_in_probe():
    ctx = CheckContext(facts={
        "hole_probes": [
            {"id": "ifc-holes-0", "clear": True, "has_wall": True},
        ],
    })
    pcs = [
        {
            "kind": "hole_center_tolerance",
            "feature": "feat-h0",
            "interface": "ifc-holes-0",
            "center": [10.0, 20.0, 0.0],
            "tolerance_mm": 0.1,
        }
    ]
    results = chk_postconditions(ctx, pcs)
    assert len(results) == 1
    assert results[0].status == "fail"
    assert len(results[0].measured["failing"]) == 1
    assert "missing center" in results[0].measured["failing"][0]["error"]


def test_hole_center_tolerance_fail_missing_params_in_postcond():
    ctx = CheckContext(facts={
        "hole_probes": [
            {"id": "ifc-holes-0", "clear": True, "has_wall": True, "center": [10.0, 20.0, 0.0]},
        ],
    })
    pcs = [
        {
            "kind": "hole_center_tolerance",
            "feature": "feat-h0",
            "interface": "ifc-holes-0",
        }
    ]
    results = chk_postconditions(ctx, pcs)
    assert len(results) == 1
    assert results[0].status == "fail"
    assert "missing expected center or tolerance" in results[0].message
