"""Focused geometric hole-center probe test against an analytic fixture."""

import importlib.util
import json
import os
import tempfile

import pytest

try:
    import cadquery as cq  # noqa: F401

    _CQ_AVAILABLE = True
except Exception:
    _CQ_AVAILABLE = False

pytestmark = pytest.mark.skipif(not _CQ_AVAILABLE, reason="cadquery not available")


def _load_driver():
    driver_path = os.path.join(
        os.path.dirname(__file__), "..", "cad_runner", "driver.py"
    )
    driver_path = os.path.abspath(driver_path)
    spec = importlib.util.spec_from_file_location("cad_runner.driver", driver_path)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
    return driver


def _analytic_hole_fixture(params: dict):
    """Simple block with a centered cylindrical through-hole."""
    import cadquery as cq

    size = float(params.get("size_mm", 30.0))
    thickness = float(params.get("thickness_mm", 8.0))
    hole_dia = float(params.get("hole_dia_mm", 6.0))

    block = cq.Workplane("XY").box(size, size, thickness, centered=(True, True, True))
    return block.faces(">Z").workplane().hole(hole_dia)


def _run_hole_probe(params: dict, probe: dict):
    driver = _load_driver()
    result = _analytic_hole_fixture(params)

    with tempfile.TemporaryDirectory() as tmp:
        cfg = {"out_dir": tmp, "name": "analytic_hole", "hole_probes": [probe]}
        facts = driver._facts_and_exports(result, cfg)
    return facts


def test_hole_center_probe_hits_centred_through_hole():
    params = {"size_mm": 30.0, "thickness_mm": 8.0, "hole_dia_mm": 6.0}
    probe = {
        "id": "center-hole",
        "kind": "bore_clear",
        "origin": [0.0, 0.0, 0.0],
        "axis": [0.0, 0.0, 1.0],
        "dia_mm": 4.0,
        "thru": True,
    }

    facts = _run_hole_probe(params, probe)
    hole_probes = facts.get("hole_probes", [])
    assert len(hole_probes) == 1, json.dumps(hole_probes, indent=2)

    result = hole_probes[0]
    assert result["id"] == "center-hole"
    assert result["kind"] == "bore_clear"
    assert result["clear"] is True, json.dumps(result, indent=2)
    assert result["has_wall"] is True, json.dumps(result, indent=2)
    assert result["bore_obstruction_mm3"] < 1e-6, json.dumps(result, indent=2)
