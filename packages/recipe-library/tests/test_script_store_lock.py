from __future__ import annotations

import os
import stat
import multiprocessing
from pathlib import Path

import pytest

import recipe_library.script_store_lock as script_lock


def _hold_lock_in_child(
    database_path: str,
    ready: multiprocessing.synchronize.Event,
    release: multiprocessing.synchronize.Event,
    result: multiprocessing.queues.Queue,
) -> None:
    try:
        with script_lock.script_store_lock(Path(database_path), required=True):
            ready.set()
            if not release.wait(10):
                raise TimeoutError("parent did not release child lock holder")
        result.put(None)
    except BaseException as exc:
        result.put(f"{type(exc).__name__}: {exc}")


def _require_flock() -> None:
    if script_lock._fcntl is None:
        pytest.skip("POSIX flock is unavailable")


def test_lock_path_uses_canonical_database_path(tmp_path) -> None:
    database_dir = tmp_path / "database"
    nested_dir = database_dir / "nested"
    nested_dir.mkdir(parents=True)

    canonical = database_dir / "recipes.db"
    equivalent = nested_dir / ".." / "recipes.db"

    assert script_lock.script_store_lock_path(equivalent) == (
        script_lock.script_store_lock_path(canonical)
    )


def test_same_parent_database_hardlink_aliases_share_lock_path(tmp_path) -> None:
    database_path = tmp_path / "recipes.db"
    alias_path = tmp_path / "recipes-alias.db"
    database_path.touch()
    os.link(database_path, alias_path)

    assert script_lock.script_store_lock_path(alias_path) == (
        script_lock.script_store_lock_path(database_path)
    )


def test_different_script_store_parents_use_distinct_lock_paths(tmp_path) -> None:
    first_parent = tmp_path / "first"
    second_parent = tmp_path / "second"
    first_parent.mkdir()
    second_parent.mkdir()

    first = script_lock.script_store_lock_path(first_parent / "recipes.db")
    second = script_lock.script_store_lock_path(second_parent / "recipes.db")

    assert first != second
    assert first.parent == first_parent
    assert second.parent == second_parent


def test_database_symlink_target_does_not_change_script_store_namespace(
    tmp_path: Path,
) -> None:
    target_parent = tmp_path / "target"
    alias_parent = tmp_path / "alias"
    target_parent.mkdir()
    alias_parent.mkdir()
    target = target_parent / "recipes.db"
    target.touch()
    alias = alias_parent / "recipes.db"
    alias.symlink_to(target)

    alias_lock = script_lock.script_store_lock_path(alias)
    target_lock = script_lock.script_store_lock_path(target)

    assert alias_lock == alias_parent / ".script-store.lock"
    assert target_lock == target_parent / ".script-store.lock"
    assert alias_lock != target_lock


def test_lock_file_is_persistent_regular_file(tmp_path) -> None:
    _require_flock()
    database_path = tmp_path / "recipes.db"
    lock_path = script_lock.script_store_lock_path(database_path)

    with script_lock.script_store_lock(database_path, required=True):
        held = lock_path.stat()
        assert stat.S_ISREG(held.st_mode)
        assert held.st_nlink == 1

    released = lock_path.stat()
    assert (released.st_dev, released.st_ino) == (held.st_dev, held.st_ino)

    with script_lock.script_store_lock(database_path, required=True):
        reacquired = lock_path.stat()

    assert (reacquired.st_dev, reacquired.st_ino) == (held.st_dev, held.st_ino)


def test_exception_releases_lock_and_allows_reacquire(tmp_path) -> None:
    _require_flock()
    assert script_lock._fcntl is not None
    database_path = tmp_path / "recipes.db"
    lock_path = script_lock.script_store_lock_path(database_path)

    with pytest.raises(RuntimeError, match="inside locked section"):
        with script_lock.script_store_lock(database_path, required=True):
            raise RuntimeError("inside locked section")

    descriptor = os.open(lock_path, os.O_RDWR)
    try:
        script_lock._fcntl.flock(
            descriptor,
            script_lock._fcntl.LOCK_EX | script_lock._fcntl.LOCK_NB,
        )
        script_lock._fcntl.flock(descriptor, script_lock._fcntl.LOCK_UN)
    finally:
        os.close(descriptor)

    with script_lock.script_store_lock(database_path, required=True):
        assert lock_path.is_file()


def test_lock_excludes_a_second_process_until_release(tmp_path) -> None:
    _require_flock()
    assert script_lock._fcntl is not None
    context = multiprocessing.get_context("spawn")
    ready = context.Event()
    release = context.Event()
    result = context.Queue()
    database_path = tmp_path / "recipes.db"
    process = context.Process(
        target=_hold_lock_in_child,
        args=(str(database_path), ready, release, result),
    )
    process.start()
    try:
        assert ready.wait(10), "child did not acquire the script-store lock"
        lock_path = script_lock.script_store_lock_path(database_path)
        descriptor = os.open(lock_path, os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                script_lock._fcntl.flock(
                    descriptor,
                    script_lock._fcntl.LOCK_EX | script_lock._fcntl.LOCK_NB,
                )
        finally:
            os.close(descriptor)

        release.set()
        process.join(10)
        assert not process.is_alive(), "child did not release the script-store lock"
        assert process.exitcode == 0
        assert result.get(timeout=2) is None

        with script_lock.script_store_lock(database_path, required=True):
            assert lock_path.is_file()
    finally:
        release.set()
        if process.is_alive():
            process.terminate()
        process.join(2)


def test_symlink_lock_is_rejected_without_mutating_target(tmp_path) -> None:
    _require_flock()
    database_path = tmp_path / "recipes.db"
    lock_path = script_lock.script_store_lock_path(database_path)
    target = tmp_path / "unrelated.txt"
    original = b"must remain unchanged"
    target.write_bytes(original)
    lock_path.symlink_to(target)

    with pytest.raises(script_lock.ScriptStoreLockError):
        with script_lock.script_store_lock(database_path, required=True):
            pytest.fail("a symlink lock must never be acquired")

    assert lock_path.is_symlink()
    assert target.read_bytes() == original


def test_missing_flock_is_optional_or_required_as_requested(
    tmp_path, monkeypatch
) -> None:
    database_path = tmp_path / "recipes.db"
    lock_path = script_lock.script_store_lock_path(database_path)
    monkeypatch.setattr(script_lock, "_fcntl", None)

    with script_lock.script_store_lock(database_path, required=False):
        pass

    assert not lock_path.exists()
    with pytest.raises(
        script_lock.ScriptStoreLockError,
        match="requires POSIX flock support",
    ):
        with script_lock.script_store_lock(database_path, required=True):
            pytest.fail("required locking must fail closed")
