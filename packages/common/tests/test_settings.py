import sys
import types
from pathlib import Path
from unittest.mock import patch

from common.settings import Settings, load_settings
from common.envcheck import capability_report


def test_load_settings_defaults():
    settings = load_settings(env={})
    assert isinstance(settings, Settings)
    assert settings.runs_dir == Path.cwd() / "runs"
    assert settings.max_run_cost_usd == 25.0
    assert settings.api_port == 8000
    assert settings.anthropic_key is None
    assert settings.onshape_keys is None


def test_load_settings_overrides():
    custom_env = {
        "LATTICE_RUNS_DIR": "/tmp/custom_runs",
        "LATTICE_MAX_RUN_COST_USD": "100.5",
        "LATTICE_API_PORT": "9000",
        "ANTHROPIC_API_KEY": "sk-" + "anthropic-test-key",
        "ONSHAPE_ACCESS_KEY": "onshape-access",
        "ONSHAPE_SECRET_KEY": "onshape-secret",
    }
    settings = load_settings(env=custom_env)
    assert settings.runs_dir == Path("/tmp/custom_runs")
    assert settings.max_run_cost_usd == 100.5
    assert settings.api_port == 9000
    assert settings.anthropic_key == "sk-" + "anthropic-test-key"
    assert settings.onshape_keys == ("onshape-access", "onshape-secret")


def test_load_settings_onshape_partial():
    # Only access key
    settings = load_settings(env={"ONSHAPE_ACCESS_KEY": "access"})
    assert settings.onshape_keys is None

    # Only secret key
    settings = load_settings(env={"ONSHAPE_SECRET_KEY": "secret"})
    assert settings.onshape_keys is None


def test_capability_report_empty():
    report = capability_report(env={})
    assert report["live_models"] is False
    assert report["live_model_provider"] is None
    assert report["onshape_live"] is False
    assert any("MB-01" in note for note in report["notes"])
    assert any("MB-02" in note for note in report["notes"])


def test_capability_report_configured():
    report = capability_report(
        env={
            "ZAI_API_KEY": "api-key",
            "ONSHAPE_ACCESS_KEY": "access",
            "ONSHAPE_SECRET_KEY": "secret",
        }
    )
    assert report["live_models"] is True
    assert report["live_model_provider"] == "zai"
    assert report["onshape_live"] is True
    assert not any("MB-01" in note for note in report["notes"])
    assert not any("MB-02" in note for note in report["notes"])


def test_capability_report_cad_kernel_true():
    mock_cq = types.ModuleType("cadquery")
    with patch.dict(sys.modules, {"cadquery": mock_cq}):
        report = capability_report(env={})
        assert report["cad_kernel"] is True
        assert not any("MB-05" in note for note in report["notes"])


def test_capability_report_cad_kernel_false():
    with patch.dict(sys.modules, {"cadquery": None}):
        report = capability_report(env={})
        assert report["cad_kernel"] is False
        assert any("MB-05" in note for note in report["notes"])
