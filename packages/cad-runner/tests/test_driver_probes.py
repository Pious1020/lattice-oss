"""Acceptance tests for the three driver probe additions (T03).

Tests:
  - good_plate: min_wall_mm_est >= 3.5, step_reimport_ok True
  - thin_wall_box: min_wall_mm_est < 1.0

All tests are skipped if cadquery cannot be imported.
"""
import json
import os
import tempfile

import pytest

# ---------------------------------------------------------------------------
# Guard: skip entire module if cadquery is unavailable
# ---------------------------------------------------------------------------
try:
    import cadquery as cq  # noqa: F401

    _CQ_AVAILABLE = True
except Exception:
    _CQ_AVAILABLE = False

pytestmark = pytest.mark.skipif(not _CQ_AVAILABLE, reason="cadquery not available")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")


def _build_fixture(fixture_name: str, params: dict):
    """Load a fixture module by name and call its build(params)."""
    import importlib.util

    path = os.path.join(FIXTURES_DIR, f"{fixture_name}.py")
    spec = importlib.util.spec_from_file_location(fixture_name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.build(params)


def _run_facts(fixture_name: str, params: dict):
    """Build the fixture, run _facts_and_exports, return the facts dict."""
    import importlib.util

    # Load driver without going through __init__
    driver_path = os.path.join(
        os.path.dirname(__file__), "..", "cad_runner", "driver.py"
    )
    driver_path = os.path.abspath(driver_path)
    spec = importlib.util.spec_from_file_location("cad_runner.driver", driver_path)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)

    result = _build_fixture(fixture_name, params)

    with tempfile.TemporaryDirectory() as tmp:
        cfg = {"out_dir": tmp, "name": fixture_name, "hole_probes": []}
        facts = driver._facts_and_exports(result, cfg)
    return facts


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestGoodPlateProbes:
    def test_min_wall_at_least_3_5(self):
        facts = _run_facts("good_plate", {"thickness_mm": 4.0})
        mw = facts.get("min_wall_mm_est")
        assert mw is not None, "min_wall_mm_est key missing"
        assert mw >= 3.5, f"Expected >= 3.5 mm, got {mw}"

    def test_step_reimport_ok(self):
        facts = _run_facts("good_plate", {"thickness_mm": 4.0})
        exports = facts.get("exports", {})
        assert exports.get("step_reimport_ok") is True, (
            f"step_reimport_ok not True; exports={json.dumps(exports, indent=2)}"
        )

    def test_glb_key_present(self):
        """GLB export either succeeds or records an error — never crashes."""
        facts = _run_facts("good_plate", {"thickness_mm": 4.0})
        exports = facts.get("exports", {})
        has_glb = "glb" in exports or "glb_error" in exports
        assert has_glb, f"Neither 'glb' nor 'glb_error' in exports: {exports.keys()}"


class TestThinWallBoxProbes:
    def test_min_wall_less_than_1mm(self):
        facts = _run_facts("thin_wall_box", {})
        mw = facts.get("min_wall_mm_est")
        assert mw is not None, "min_wall_mm_est key missing"
        assert mw < 1.0, f"Expected < 1.0 mm (thin wall), got {mw}"

    def test_step_reimport_ok(self):
        facts = _run_facts("thin_wall_box", {})
        exports = facts.get("exports", {})
        # Reimport should succeed for a valid solid
        assert exports.get("step_reimport_ok") is True, (
            f"step_reimport_ok not True; exports={json.dumps(exports, indent=2)}"
        )

    def test_glb_key_present(self):
        facts = _run_facts("thin_wall_box", {})
        exports = facts.get("exports", {})
        has_glb = "glb" in exports or "glb_error" in exports
        assert has_glb, f"Neither 'glb' nor 'glb_error' in exports: {exports.keys()}"


class TestExistingKeysIntact:
    """Ensure no existing key names were broken."""

    def test_existing_facts_keys_present(self):
        facts = _run_facts("good_plate", {})
        for key in ("solid_count", "is_valid", "volume_mm3", "bbox_mm", "center_of_mass",
                    "hole_probes"):
            assert key in facts, f"Missing existing key: {key}"

    def test_existing_exports_keys_present(self):
        facts = _run_facts("good_plate", {})
        exports = facts.get("exports", {})
        for key in ("step", "stl"):
            assert key in exports, f"Missing existing exports key: {key}"


def test_degenerate_zone_probe_is_a_structured_hard_failure():
    from cad_runner.driver import _run_zone_clear_probe

    geometry = cq.Workplane("XY").box(10.0, 10.0, 2.0).val()
    result = _run_zone_clear_probe(
        geometry,
        {
            "id": "zone-degenerate",
            "kind": "zone_clear",
            "min": [1.0, 1.0, 1.0],
            "max": [1.0, 2.0, 2.0],
        },
    )

    assert result["clear"] is False
    assert result["intersection_mm3"] is None
    assert result["error_code"] == "degenerate_zone"
    assert "positive extent" in result["error"]
