"""Lifecycle supervision for explicitly enabled retention maintenance."""

from __future__ import annotations

import asyncio
import multiprocessing
from pathlib import Path
import time

import pytest

from api import main
from api.config import RuntimeConfig
from api.jobs import JobStore


def _wedged_retention_job(*_args) -> None:
    time.sleep(60)


def test_disabled_retention_returns_before_root_discovery_or_spawn(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(main, "RUNTIME_CONFIG", RuntimeConfig())
    monkeypatch.setattr(main, "STORE", JobStore(tmp_path / "index.json"))

    class NoDiscovery:
        def glob(self, _pattern: str):
            raise AssertionError("disabled retention discovered roots")

    monkeypatch.setattr(main, "EXAMPLES_DIR", NoDiscovery())
    monkeypatch.setattr(
        main.multiprocessing,
        "get_context",
        lambda _method: (_ for _ in ()).throw(
            AssertionError("disabled retention spawned a child")
        ),
    )

    main._run_retention(deadline_s=0.2)


def test_retention_child_is_terminated_and_reaped_at_lifecycle_deadline(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store = JobStore(tmp_path / "runs" / "index.json")
    examples = tmp_path / "examples"
    examples.mkdir()
    monkeypatch.setattr(
        main,
        "RUNTIME_CONFIG",
        RuntimeConfig(retention_enabled=True, retention_dry_run=False),
    )
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setattr(main, "EXAMPLES_DIR", examples)
    monkeypatch.setattr(main, "execute_retention_job", _wedged_retention_job)

    started = time.monotonic()
    main._run_retention(deadline_s=0.2)
    elapsed = time.monotonic() - started

    assert elapsed < 0.4
    assert all(
        child.name != "lattice-api-retention"
        for child in multiprocessing.active_children()
    )


def test_retention_supervision_failure_quarantines_api_process_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = JobStore(tmp_path / "runs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setattr(
        main,
        "RUNTIME_CONFIG",
        RuntimeConfig(
            retention_enabled=True,
            retention_dry_run=False,
            shutdown_deadline_seconds=0.2,
            shutdown_cooperative_grace_seconds=0.01,
        ),
    )
    monkeypatch.setattr(
        main,
        "_run_retention",
        lambda **_kwargs: (_ for _ in ()).throw(
            RuntimeError("retention child may still be alive")
        ),
    )

    async def exercise() -> None:
        context = main.lifespan(main.app)
        await context.__aenter__()
        with pytest.raises(RuntimeError, match="shutdown did not complete safely"):
            await context.__aexit__(None, None, None)

    try:
        asyncio.run(exercise())
        with pytest.raises(RuntimeError, match="another Lattice API worker"):
            with main._api_process_lock():
                raise AssertionError("unsafe retention released the API process lock")
    finally:
        main._release_quarantined_api_locks_for_tests()
