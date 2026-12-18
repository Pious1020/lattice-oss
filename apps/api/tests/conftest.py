"""Test-only capabilities shared by the API suite."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
import sys

import pytest


_api_main = importlib.import_module("api.main")
_api_package = sys.modules["api"]
_test_runtime_root = Path(os.environ["LATTICE_TEST_RUNTIME_ROOT"]).resolve()
_test_runs_index = Path(os.environ["LATTICE_RUNS_INDEX"]).resolve()
_test_runs_dir = Path(os.environ["LATTICE_RUNS_DIR"]).resolve()

if _api_main.STORE.path.resolve() != _test_runs_index:
    raise RuntimeError("API tests are not using the repository pytest runtime")
if _test_runs_index.parent != _test_runs_dir:
    raise RuntimeError("API test index and run directory do not share an isolated root")
if not _test_runs_index.is_relative_to(_test_runtime_root):
    raise RuntimeError("API test index escaped the repository pytest runtime")
if not _api_main.EXAMPLES_DIR.resolve().is_relative_to(_test_runtime_root):
    raise RuntimeError("API example runs escaped the repository pytest runtime")


# Collection imports several legacy modules that enter an application lifespan
# from module-scoped fixtures.  Inject the private in-process capability before
# those fixtures can construct their WorkerRuntime.  A fresh server process does
# not import this test conftest, so LATTICE_API_SYNC cannot enable the path alone.
_api_main._ALLOW_SYNCHRONOUS_TEST_EXECUTION = True


@pytest.fixture(autouse=True)
def _preserve_api_main_identity():
    """Restore and report any test that replaces the canonical API module."""

    yield

    cached_main = sys.modules.get("api.main")
    cached_package = sys.modules.get("api")
    package_main = getattr(cached_package, "main", None)
    if (
        cached_main is _api_main
        and cached_package is _api_package
        and package_main is _api_main
    ):
        return

    sys.modules["api"] = _api_package
    sys.modules["api.main"] = _api_main
    _api_package.main = _api_main
    pytest.fail("test replaced the canonical api.main module identity")


@pytest.fixture(autouse=True)
def _inject_synchronous_test_capability(monkeypatch):
    """Allow legacy synchronous fixtures without exposing a server env switch."""

    monkeypatch.setattr(_api_main, "_ALLOW_SYNCHRONOUS_TEST_EXECUTION", True)
