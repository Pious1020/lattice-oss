"""Regression and contract tests for the thin-wall geometry probe.

Ensures that thin walls are accurately detected and reported by the driver's min-wall estimation.
"""
import os
import tempfile
import pytest

try:
    import cadquery as cq  # noqa: F401
    _CQ_AVAILABLE = True
except Exception:
    _CQ_AVAILABLE = False

pytestmark = pytest.mark.skipif(not _CQ_AVAILABLE, reason="cadquery not available")

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")

def _build_fixture(fixture_name: str, params: dict):
    import importlib.util
    path = os.path.join(FIXTURES_DIR, f"{fixture_name}.py")
    spec = importlib.util.spec_from_file_location(fixture_name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.build(params)

def _run_facts(fixture_name: str, params: dict):
    import importlib.util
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

def test_thin_wall_probe_regression_0_8mm():
    """Verify that thin_wall_box with 0.8mm wall returns a wall estimate below 1.0mm."""
    facts = _run_facts("thin_wall_box", {"wall_mm": 0.8})
    mw = facts.get("min_wall_mm_est")
    assert mw is not None, "min_wall_mm_est key missing"
    assert mw < 1.0, f"Expected < 1.0 mm for 0.8mm wall, got {mw}"
    # The estimate should be reasonably close to the actual wall thickness of 0.8mm
    assert 0.4 <= mw <= 1.0, f"Expected estimate to be in [0.4, 1.0] for 0.8mm wall, got {mw}"

def test_thin_wall_probe_regression_0_5mm():
    """Verify that thin_wall_box with 0.5mm wall returns a smaller wall estimate."""
    facts = _run_facts("thin_wall_box", {"wall_mm": 0.5})
    mw = facts.get("min_wall_mm_est")
    assert mw is not None, "min_wall_mm_est key missing"
    assert mw < 0.7, f"Expected < 0.7 mm for 0.5mm wall, got {mw}"
    assert 0.2 <= mw <= 0.7, f"Expected estimate to be in [0.2, 0.7] for 0.5mm wall, got {mw}"
