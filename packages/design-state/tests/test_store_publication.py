"""Interprocess lock recovery and compare-and-swap publication tests."""

from __future__ import annotations

import errno
import json
import multiprocessing
import os
import selectors
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from design_state.models import Transform
from design_state.store import StateStore, StoreHeadChangedError, StoreLockedError


def _cas_commit_worker(
    store_root: str,
    expected_parent: str,
    barrier: multiprocessing.synchronize.Barrier,
    results: multiprocessing.queues.Queue,
    worker_name: str,
) -> None:
    try:
        store = StateStore(store_root)
        barrier.wait(timeout=15)
        entity_id = f"xf-{worker_name}"
        version = store.commit(
            message=f"CAS publication from {worker_name}",
            changed=[entity_id],
            author={"kind": "test", "name": worker_name},
            expected_parent=expected_parent,
            staged_entities=[
                Transform(
                    id=entity_id,
                    translation_mm=(
                        1.0 if worker_name == "first" else 2.0,
                        0.0,
                        0.0,
                    ),
                )
            ],
        )
        results.put(("published", version.id, version.parent, entity_id))
    except StoreHeadChangedError as exc:
        results.put(("conflict", exc.expected_parent, exc.actual_parent))
    except BaseException as exc:
        results.put(("error", type(exc).__name__, str(exc)))


def test_sigkill_releases_interprocess_lock_for_reopen(tmp_path: Path) -> None:
    script = """
import sys
import time
from design_state.store import StateStore

store = StateStore(sys.argv[1])
with store.lock():
    print("LOCKED", flush=True)
    time.sleep(60)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    try:
        assert selector.select(timeout=15), "child did not acquire the store lock"
        assert process.stdout.readline().strip() == "LOCKED"
        process.kill()
        process.wait(timeout=15)
        assert process.returncode == -signal.SIGKILL
    finally:
        selector.close()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=15)
        process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()

    lock_path = tmp_path / ".lock"
    inode_before = lock_path.stat().st_ino
    reopened = StateStore(tmp_path)
    with reopened.lock(timeout_seconds=1):
        assert lock_path.stat().st_ino == inode_before


def test_sigkill_during_staged_cas_restores_the_complete_parent(
    tmp_path: Path,
) -> None:
    store = StateStore(tmp_path)
    base = store.commit(message="base", changed=[], expected_parent=None)
    store.save(
        Transform(
            id="xf-preexisting-pending",
            translation_mm=(0.5, 0.0, 0.0),
        )
    )
    contender = StateStore(tmp_path)
    script = """
import sys
import time
from design_state.models import Transform
from design_state.store import StateStore

store = StateStore(sys.argv[1])
def pause_before_publish(version, source_bytes):
    print("STAGED", flush=True)
    time.sleep(60)
store._publish_generation_from_source_locked = pause_before_publish
store.commit(
    message="killed staged candidate",
    changed=["xf-killed"],
    expected_parent=sys.argv[2],
    staged_entities=[
        Transform(id="xf-killed", translation_mm=(9.0, 0.0, 0.0))
    ],
)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path), base.id],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    try:
        assert selector.select(timeout=15), "child did not apply its staged candidate"
        assert process.stdout.readline().strip() == "STAGED"
        process.kill()
        process.wait(timeout=15)
        assert process.returncode == -signal.SIGKILL
    finally:
        selector.close()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=15)
        process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()

    assert contender.exists("xf-preexisting-pending")
    assert not contender.exists("xf-killed")

    winner = contender.commit(
        message="post-crash contender",
        changed=["xf-survivor"],
        expected_parent=base.id,
        staged_entities=[
            Transform(id="xf-survivor", translation_mm=(1.0, 0.0, 0.0))
        ],
    )
    assert contender.head() is not None
    assert contender.head().id == winner.id
    assert not contender.exists("xf-killed")
    assert contender.exists("xf-survivor")
    assert not (tmp_path / ".staged-publication.pending").exists()


def test_sigkill_after_generation_publish_rolls_mutable_head_forward(
    tmp_path: Path,
) -> None:
    store = StateStore(tmp_path)
    base = store.commit(message="base", changed=[], expected_parent=None)
    script = """
import sys
import time
from design_state.models import Transform
from design_state.store import StateStore

store = StateStore(sys.argv[1])
def pause_before_head_swap(source_bytes):
    print("GENERATION_PUBLISHED", flush=True)
    time.sleep(60)
store._replace_head_bytes = pause_before_head_swap
store.commit(
    message="published candidate awaiting head",
    changed=["xf-roll-forward"],
    expected_parent=sys.argv[2],
    staged_entities=[
        Transform(id="xf-roll-forward", translation_mm=(3.0, 0.0, 0.0))
    ],
)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path), base.id],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    try:
        assert selector.select(timeout=15), (
            "child did not publish its immutable generation"
        )
        assert process.stdout.readline().strip() == "GENERATION_PUBLISHED"
        process.kill()
        process.wait(timeout=15)
        assert process.returncode == -signal.SIGKILL
    finally:
        selector.close()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=15)
        process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()

    reopened = StateStore(tmp_path)
    assert reopened.exists("xf-roll-forward")
    assert reopened.head() is not None
    assert reopened.head().parent == base.id
    assert not (tmp_path / ".staged-publication.pending").exists()


def test_forked_child_leaving_inherited_context_does_not_unlock_parent(
    tmp_path: Path,
) -> None:
    holder = StateStore(tmp_path)
    contender = StateStore(tmp_path)
    lock_context = holder.lock()
    lock_context.__enter__()
    try:
        child_pid = os.fork()
        if child_pid == 0:
            exit_code = 0
            try:
                lock_context.__exit__(None, None, None)
            except BaseException:
                exit_code = 1
            os._exit(exit_code)

        waited_pid, status = os.waitpid(child_pid, 0)
        assert waited_pid == child_pid
        assert os.WIFEXITED(status)
        assert os.WEXITSTATUS(status) == 0
        with pytest.raises(StoreLockedError, match="locked"):
            with contender.lock():
                pytest.fail("forked child released its parent's store lock")
    finally:
        lock_context.__exit__(None, None, None)

    with contender.lock():
        pass


def test_lock_contention_fails_within_the_requested_bound(tmp_path: Path) -> None:
    holder = StateStore(tmp_path)
    contender = StateStore(tmp_path)

    with holder.lock():
        started = time.monotonic()
        with pytest.raises(StoreLockedError, match="locked"):
            with contender.lock(timeout_seconds=0.05):
                pytest.fail("contender acquired an already-held store lock")
        elapsed = time.monotonic() - started

    assert elapsed < 1


def test_directory_fsync_propagates_real_io_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = StateStore(tmp_path)
    real_fsync = os.fsync

    def fail_directory_fsync(descriptor: int) -> None:
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError(errno.EIO, "simulated directory fsync failure")
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", fail_directory_fsync)
    with pytest.raises(OSError) as caught:
        store.commit(
            message="must not hide failed durability barrier",
            changed=[],
            expected_parent=None,
        )

    assert caught.value.errno == errno.EIO


def test_marker_fsync_failure_retains_recoverable_previous_head(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = StateStore(tmp_path)
    base = store.commit(message="base", changed=[], expected_parent=None)
    pending = Transform(
        id="xf-pending-before-marker-failure",
        translation_mm=(0.5, 0.0, 0.0),
    )
    store.save(pending)
    real_fsync_dir = store._fsync_dir
    failed_marker_barrier = False

    def fail_marker_barrier(path: Path) -> None:
        nonlocal failed_marker_barrier
        if (
            path == tmp_path
            and (tmp_path / ".staged-publication.pending").exists()
            and not failed_marker_barrier
        ):
            failed_marker_barrier = True
            raise OSError(
                errno.EIO,
                "simulated marker directory fsync failure",
            )
        real_fsync_dir(path)

    monkeypatch.setattr(store, "_fsync_dir", fail_marker_barrier)
    with pytest.raises(OSError) as caught:
        store.commit(
            message="candidate with failed marker barrier",
            changed=["xf-marker-candidate"],
            expected_parent=base.id,
            staged_entities=[
                Transform(
                    id="xf-marker-candidate",
                    translation_mm=(1.0, 0.0, 0.0),
                )
            ],
        )
    assert caught.value.errno == errno.EIO
    assert failed_marker_barrier
    assert (tmp_path / ".staged-publication.pending").exists()
    assert (tmp_path / ".staged-publication.previous-head").is_dir()

    monkeypatch.setattr(store, "_fsync_dir", real_fsync_dir)
    reopened = StateStore(tmp_path)
    assert reopened.load(pending.id) == pending
    assert not reopened.exists("xf-marker-candidate")
    assert not (tmp_path / ".staged-publication.pending").exists()


def test_generation_fsync_failure_reestablishes_barrier_before_rollforward(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = StateStore(tmp_path)
    base = store.commit(message="base", changed=[], expected_parent=None)
    real_fsync_dir = store._fsync_dir
    failed_once = False

    def fail_first_generation_barrier(path: Path) -> None:
        nonlocal failed_once
        if path == tmp_path / "generations" and not failed_once:
            failed_once = True
            raise OSError(
                errno.EIO,
                "simulated generation directory fsync failure",
            )
        real_fsync_dir(path)

    monkeypatch.setattr(
        store,
        "_fsync_dir",
        fail_first_generation_barrier,
    )
    with pytest.raises(OSError) as caught:
        store.commit(
            message="candidate with failed generation barrier",
            changed=["xf-generation-candidate"],
            expected_parent=base.id,
            staged_entities=[
                Transform(
                    id="xf-generation-candidate",
                    translation_mm=(2.0, 0.0, 0.0),
                )
            ],
        )
    assert caught.value.errno == errno.EIO
    assert failed_once
    assert store.exists("xf-generation-candidate")
    assert store.head() is not None
    assert store.head().parent == base.id
    assert not (tmp_path / ".staged-publication.pending").exists()


@pytest.mark.parametrize("timeout_seconds", [-1, float("inf"), float("nan")])
def test_lock_rejects_unbounded_or_negative_timeouts(
    tmp_path: Path,
    timeout_seconds: float,
) -> None:
    store = StateStore(tmp_path)

    with pytest.raises(ValueError, match="finite and non-negative"):
        with store.lock(timeout_seconds=timeout_seconds):
            pytest.fail("invalid lock timeout must fail before acquisition")


def test_symlink_lock_is_rejected_without_touching_its_target(tmp_path: Path) -> None:
    target = tmp_path / "unrelated.txt"
    target.write_bytes(b"must remain unchanged")
    (tmp_path / ".lock").symlink_to(target)

    with pytest.raises(StoreLockedError, match="lock"):
        StateStore(tmp_path)

    assert target.read_bytes() == b"must remain unchanged"


def test_staged_commit_rejects_symlinked_mutable_head(
    tmp_path: Path,
) -> None:
    root = tmp_path / "state"
    target = tmp_path / "unrelated-entities"
    root.mkdir()
    target.mkdir()
    (root / "entities").symlink_to(target, target_is_directory=True)
    store = StateStore(root)

    with pytest.raises(
        ValueError,
        match="mutable entity head must be a regular directory",
    ):
        store.commit(
            message="must not stage through a symlinked head",
            changed=["xf-symlink-attempt"],
            expected_parent=None,
            staged_entities=[
                Transform(
                    id="xf-symlink-attempt",
                    translation_mm=(1.0, 0.0, 0.0),
                )
            ],
        )

    assert list(target.iterdir()) == []


def test_commit_cas_mismatch_writes_no_log_record_or_generation(tmp_path: Path) -> None:
    store = StateStore(tmp_path)
    base = store.commit(
        message="initial",
        changed=[],
        expected_parent=None,
    )
    log_path = tmp_path / "versions.jsonl"
    log_before = log_path.read_bytes()
    generations_before = store.generations()

    with pytest.raises(StoreHeadChangedError) as caught:
        store.commit(
            message="stale publication",
            changed=[],
            expected_parent=None,
        )

    assert caught.value.expected_parent is None
    assert caught.value.actual_parent == base.id
    assert log_path.read_bytes() == log_before
    assert store.generations() == generations_before
    assert not list((tmp_path / "generations").glob(".*.partial"))


def test_head_reports_complete_publication_after_an_orphan_log_tail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = StateStore(tmp_path)
    base = store.commit(message="base", changed=[], expected_parent=None)
    real_publish = store._publish_generation_from_source_locked

    def fail_publication(_version, _source_bytes):
        raise OSError("simulated generation publication failure")

    monkeypatch.setattr(
        store,
        "_publish_generation_from_source_locked",
        fail_publication,
    )
    with pytest.raises(OSError, match="simulated generation"):
        store.commit(
            message="orphaned log record",
            changed=["xf-retry"],
            expected_parent=base.id,
            staged_entities=[
                Transform(id="xf-retry", translation_mm=(1.0, 0.0, 0.0))
            ],
        )

    assert store.log_head() is not None
    assert store.log_head().id == "ver-0001"
    assert store.head() is not None
    assert store.head().id == base.id
    monkeypatch.setattr(
        store,
        "_publish_generation_from_source_locked",
        real_publish,
    )

    retried = store.commit(
        message="retry from complete head",
        changed=["xf-retry"],
        expected_parent=store.head().id,
        staged_entities=[
            Transform(id="xf-retry", translation_mm=(1.0, 0.0, 0.0))
        ],
    )

    assert retried.id == "ver-0002"
    assert retried.parent == base.id
    assert store.head().id == retried.id


def test_failed_staged_candidate_cannot_leak_into_the_next_winner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = StateStore(tmp_path)
    base = store.commit(message="base", changed=[], expected_parent=None)
    pending = Transform(
        id="xf-preexisting-pending",
        translation_mm=(0.5, 0.0, 0.0),
    )
    store.save(pending)
    real_publish = store._publish_generation_from_source_locked

    def fail_after_staging(_version, _source_bytes):
        raise OSError("simulated failure after staging")

    monkeypatch.setattr(
        store,
        "_publish_generation_from_source_locked",
        fail_after_staging,
    )
    with pytest.raises(OSError, match="failure after staging"):
        store.commit(
            message="failed candidate",
            changed=["xf-failed"],
            expected_parent=base.id,
            staged_entities=[
                Transform(id="xf-failed", translation_mm=(1.0, 0.0, 0.0))
            ],
        )

    assert not store.exists("xf-failed")
    assert store.load(pending.id) == pending
    monkeypatch.setattr(
        store,
        "_publish_generation_from_source_locked",
        real_publish,
    )
    winner = store.commit(
        message="winner",
        changed=["xf-winner"],
        expected_parent=base.id,
        staged_entities=[
            Transform(id="xf-winner", translation_mm=(2.0, 0.0, 0.0))
        ],
    )

    assert {entity.id for entity in store.by_type("transform")} == {"xf-winner"}
    assert {
        entity.id
        for entity in store.restore_generation(winner.id)
        if isinstance(entity, Transform)
    } == {"xf-winner"}


def test_commit_cas_is_compatible_with_an_explicit_outer_store_lock(
    tmp_path: Path,
) -> None:
    store = StateStore(tmp_path)

    with store.lock():
        version = store.commit(
            message="initial under caller lock",
            changed=[],
            expected_parent=None,
        )

    assert version.parent is None
    assert store.generations() == [version.id]


def test_outer_lock_covers_a_fresh_store_instance_in_the_same_execution(
    tmp_path: Path,
) -> None:
    lock_owner = StateStore(tmp_path)

    with lock_owner.lock():
        fresh = StateStore(tmp_path)
        version = fresh.commit(
            message="cross-instance transaction",
            changed=["xf-cross-instance"],
            expected_parent=None,
            staged_entities=[
                Transform(
                    id="xf-cross-instance",
                    translation_mm=(1.0, 0.0, 0.0),
                )
            ],
        )

    assert version.parent is None
    assert lock_owner.generations() == [version.id]


def test_restored_head_cas_detects_a_newer_concurrent_publication(
    tmp_path: Path,
) -> None:
    original = StateStore(tmp_path)
    base = original.commit(message="base", changed=[], expected_parent=None)
    tail = original.commit(
        message="pre-existing abandoned tail",
        changed=[],
        expected_parent=base.id,
    )
    resumed = StateStore(tmp_path)
    resumed.restore_head(base.id)

    concurrent = StateStore(tmp_path)
    winner = concurrent.commit(
        message="concurrent publication",
        changed=[],
        expected_parent=tail.id,
    )
    generations_before_conflict = concurrent.generations()
    log_before_conflict = (tmp_path / "versions.jsonl").read_bytes()

    with pytest.raises(StoreHeadChangedError) as caught:
        resumed.commit(
            message="stale restored branch",
            changed=[],
            expected_parent=base.id,
        )

    assert caught.value.expected_parent == base.id
    assert caught.value.actual_parent == winner.id
    assert resumed.generations() == generations_before_conflict
    assert (tmp_path / "versions.jsonl").read_bytes() == log_before_conflict


def test_concurrent_commits_from_one_expected_parent_have_one_cas_winner(
    tmp_path: Path,
) -> None:
    store = StateStore(tmp_path)
    base = store.commit(message="base", changed=[], expected_parent=None)
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(3)
    results = context.Queue()
    processes = [
        context.Process(
            target=_cas_commit_worker,
            args=(str(tmp_path), base.id, barrier, results, worker_name),
        )
        for worker_name in ("first", "second")
    ]
    for process in processes:
        process.start()
    try:
        barrier.wait(timeout=15)
        outcomes = [results.get(timeout=45) for _process in processes]
        for process in processes:
            process.join(timeout=45)
            assert not process.is_alive(), "CAS worker did not exit"
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
            process.join(timeout=5)
        results.close()
        results.join_thread()

    assert sorted(outcome[0] for outcome in outcomes) == ["conflict", "published"]
    published = next(outcome for outcome in outcomes if outcome[0] == "published")
    conflict = next(outcome for outcome in outcomes if outcome[0] == "conflict")
    winner_id = published[1]
    assert published[2] == base.id
    assert conflict[1:] == (base.id, winner_id)
    assert store.generations() == [base.id, winner_id]
    winner_entity_id = published[3]
    assert {entity.id for entity in store.by_type("transform")} == {
        winner_entity_id
    }
    assert {
        entity.id
        for entity in store.restore_generation(winner_id)
        if isinstance(entity, Transform)
    } == {winner_entity_id}

    records = [
        json.loads(line)
        for line in (tmp_path / "versions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [record["id"] for record in records] == [base.id, winner_id]
