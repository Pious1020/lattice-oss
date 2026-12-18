"""Repository-wide pytest isolation for the local API runtime.

The full suite collects ``packages/`` before ``apps/``.  Some package tests
import :mod:`api.main` during collection, so API-local fixtures are too late to
keep the module from binding to the repository's real ``runs/index.json`` and
``examples/*/runs`` directories.  Bootstrap one process-owned runtime before
any test module can import the API.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys
import tempfile


_REPO_ROOT = Path(__file__).resolve().parent
_TEST_RUNTIME = tempfile.TemporaryDirectory(prefix="lattice-pytest-runtime-")
_TEST_RUNTIME_ROOT = Path(_TEST_RUNTIME.name).resolve()
_TEST_RUNS_DIR = _TEST_RUNTIME_ROOT / "runs"
_TEST_RUNS_INDEX = _TEST_RUNS_DIR / "index.json"
_TEST_REPO_ROOT = _TEST_RUNTIME_ROOT / "repo"
_TEST_EXAMPLES_DIR = _TEST_REPO_ROOT / "examples"


def _copy_example_sources() -> None:
    """Mirror immutable example inputs without repository run artifacts."""

    source_root = _REPO_ROOT / "examples"
    _TEST_EXAMPLES_DIR.mkdir(parents=True)
    for source in sorted(source_root.iterdir()):
        if source.name in {".DS_Store", "__pycache__", "runs"}:
            continue
        target = _TEST_EXAMPLES_DIR / source.name
        if source.is_dir():
            shutil.copytree(
                source,
                target,
                ignore=shutil.ignore_patterns(".DS_Store", "__pycache__", "runs"),
            )
        elif source.is_file():
            shutil.copy2(source, target)

    # A legacy API test derives apps/web from EXAMPLES_DIR.  Mirror that
    # read-only input too, while keeping all generated example output in
    # process-owned scratch.
    web_source = _REPO_ROOT / "apps" / "web"
    web_target = _TEST_REPO_ROOT / "apps" / "web"
    if web_source.is_dir():
        shutil.copytree(web_source, web_target)


def _configure_api_test_runtime() -> None:
    """Bind API globals to process-owned paths before collection imports."""

    if "api.main" in sys.modules:
        raise RuntimeError(
            "api.main was imported before repository pytest isolation was configured"
        )

    _TEST_RUNS_DIR.mkdir(parents=True)
    _copy_example_sources()
    os.environ["LATTICE_TEST_RUNTIME_ROOT"] = str(_TEST_RUNTIME_ROOT)
    os.environ["LATTICE_RUNS_DIR"] = str(_TEST_RUNS_DIR)
    os.environ["LATTICE_RUNS_INDEX"] = str(_TEST_RUNS_INDEX)
    # The model budget ledger is durable and cross-process, so without this the
    # suite reads and writes the OWNER'S REAL SPEND LEDGER: tests reserve
    # against real budget, a killed run leaks an unreclaimable reservation into
    # it, and every test breaks the moment the owner's cap changes. Measured:
    # 12 generated-CAD tests failed with LedgerStateError after the cap moved,
    # before any assertion ran.
    # §161: without this every executor test makes a LIVE PAID provider call
    # during canonical planning before any authoring happens — measured at ~95s
    # of network in a single unit test, which is why the suite appeared to hang.
    # Production never sets this; model-backed planning stays the default there.
    os.environ["LATTICE_OFFLINE_PLANNER"] = "1"
    os.environ["LATTICE_MODEL_LEDGER_PATH"] = str(_TEST_RUNTIME_ROOT / "budget-v1.json")
    os.environ["LATTICE_MODEL_AUDIT_PATH"] = str(
        _TEST_RUNTIME_ROOT / "model-calls-v1.jsonl"
    )

    # Import after setting the environment so STORE cannot bind to owner data.
    from api import main as api_main

    api_main.EXAMPLES_DIR = _TEST_EXAMPLES_DIR
    api_main._ALLOW_SYNCHRONOUS_TEST_EXECUTION = True

    if api_main.STORE.path.resolve() != _TEST_RUNS_INDEX:
        raise RuntimeError("API pytest store escaped its process-owned runtime")
    if api_main.EXAMPLES_DIR.resolve() != _TEST_EXAMPLES_DIR:
        raise RuntimeError("API pytest examples escaped their process-owned runtime")


_configure_api_test_runtime()


import pytest


@pytest.fixture(autouse=True)
def _isolate_model_audit_log(tmp_path, monkeypatch):
    """Give every test its own model-call audit log.

    ``_configure_api_test_runtime`` sets ``LATTICE_MODEL_AUDIT_PATH`` once per
    session, and ``Router.__init__`` prefers that env var over deriving the audit
    path from an explicit ledger. So every Router in a session appended to ONE
    file, and any test asserting on the exact event sequence -- for example
    ``events == ["started", "failed"]`` -- instead saw every earlier test's
    events. The signature was distinctive: each test passed in isolation and
    failed when its file ran as a whole, and which tests failed changed as
    ordering changed.

    Per-test isolation is the correct scope. Accumulation across calls WITHIN one
    test still works, which is what those assertions are actually about.
    """

    monkeypatch.setenv(
        "LATTICE_MODEL_AUDIT_PATH", str(tmp_path / "model-calls-v1.jsonl")
    )
