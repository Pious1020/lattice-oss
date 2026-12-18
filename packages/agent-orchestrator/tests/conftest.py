"""Cross-package test capabilities for API-backed orchestration fixtures."""

from __future__ import annotations

import importlib

import pytest


# API production intentionally ignores LATTICE_API_SYNC by itself. These
# integration tests run inside pytest and need the same explicit in-process
# capability injection as apps/api/tests/conftest.py before any TestClient
# lifespan constructs its WorkerRuntime.
_api_main = importlib.import_module("api.main")
_api_main._ALLOW_SYNCHRONOUS_TEST_EXECUTION = True


@pytest.fixture(autouse=True)
def _inject_synchronous_api_test_capability(monkeypatch):
    monkeypatch.setattr(_api_main, "_ALLOW_SYNCHRONOUS_TEST_EXECUTION", True)
