"""Safe, opt-in, idempotent retention engine tests."""

from __future__ import annotations

import json
import multiprocessing
import os
import time
from pathlib import Path

import pytest

import api.retention as retention_module
from api.jobs import JobStore
from api.retention import (
    RetentionEngine,
    RetentionPolicy,
    RetentionSafetyError,
    execute_retention_job,
)


def _run(store: JobStore, root: Path, run_id: str, *, status="finished", age=0):
    run_dir = root / run_id
    run_dir.mkdir(parents=True)
    artifact = run_dir / "artifact.bin"
    artifact.write_bytes(run_id.encode() * 10)
    modified = time.time() - age
    os.utime(artifact, (modified, modified))
    os.utime(run_dir, (modified, modified))
    store.put(
        run_id,
        {"id": run_id, "status": status, "run_dir": str(run_dir)},
    )
    return run_dir


def _engine(tmp_path):
    root = tmp_path / "runs"
    root.mkdir()
    store = JobStore(tmp_path / "index.json")
    engine = RetentionEngine(
        store=store,
        allowed_roots=(root,),
        ledger_path=tmp_path / "retention" / "deletions.jsonl",
    )
    return engine, store, root


def test_default_policy_is_a_true_no_scan_no_op(tmp_path, monkeypatch) -> None:
    engine, store, root = _engine(tmp_path)
    run_dir = _run(store, root, "old", age=100_000)
    policy = RetentionPolicy(max_age_seconds=1)
    monkeypatch.setattr(
        store,
        "all_records",
        lambda: (_ for _ in ()).throw(AssertionError("disabled retention scanned")),
    )

    plan = engine.execute(policy)

    assert plan.enabled is False and plan.dry_run is True
    assert plan.candidates == ()
    assert plan.total_terminal_runs == 0
    assert run_dir.exists()
    assert store.get("old") is not None
    assert not engine.ledger_path.exists()
    assert not engine.ledger_path.parent.exists()


def test_enabled_dry_run_scans_but_never_mutates(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    run_dir = _run(store, root, "old", age=100_000)

    plan = engine.execute(
        RetentionPolicy(enabled=True, dry_run=True, max_age_seconds=1)
    )

    assert [item.run_id for item in plan.candidates] == ["old"]
    assert run_dir.exists()
    assert store.get("old") is not None
    assert not engine.ledger_path.exists()


def test_age_count_and_bytes_select_oldest_deterministically(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    _run(store, root, "oldest", age=300)
    _run(store, root, "middle", age=200)
    _run(store, root, "newest", age=100)

    plan = engine.plan(
        RetentionPolicy(
            enabled=True,
            max_age_seconds=250,
            max_terminal_runs=2,
            max_bytes=120,
        )
    )

    selected = {item.run_id: set(item.reasons) for item in plan.candidates}
    assert "oldest" in selected
    assert "maximum_age" in selected["oldest"]
    assert "maximum_terminal_runs" in selected["oldest"]
    assert plan.total_terminal_runs == 3


def test_max_bytes_includes_safely_inspectable_protected_terminal_runs(
    tmp_path,
) -> None:
    engine, store, root = _engine(tmp_path)
    protected_dir = _run(store, root, "protected", age=200)
    protected_dir.joinpath("artifact.bin").write_bytes(b"p" * 4096)
    store.admin_update("protected", reason="pin fixture", pinned=True)
    eligible_dir = _run(store, root, "eligible", age=100)
    eligible_bytes = eligible_dir.joinpath("artifact.bin").stat().st_size

    plan = engine.plan(RetentionPolicy(enabled=True, max_bytes=4096))

    assert plan.total_bytes == 4096 + eligible_bytes
    assert plan.protected_run_ids == ("protected",)
    assert [(item.run_id, item.reasons) for item in plan.candidates] == [
        ("eligible", ("maximum_bytes",))
    ]


def test_active_parent_approval_and_referenced_artifacts_are_protected(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    _run(store, root, "parent", age=1000)
    _run(store, root, "child", age=900)
    store.admin_update("child", reason="link fixture", parent="parent")
    _run(store, root, "approved", age=800)
    store.admin_update("approved", reason="approval fixture", approvals=["ok"])
    _run(store, root, "referenced", age=700)
    store.admin_update(
        "referenced", reason="artifact fixture", referenced_artifacts=["sha256"]
    )
    _run(store, root, "active", status="running", age=600)

    plan = engine.plan(RetentionPolicy(enabled=True, max_age_seconds=1))

    assert {"parent", "approved", "referenced", "active"} <= set(
        plan.protected_run_ids
    )
    assert {item.run_id for item in plan.candidates} == {"child"}


def test_symlink_escape_and_hardlink_ambiguity_are_never_candidates(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.txt").write_text("owner")
    symlink = root / "escape"
    symlink.symlink_to(outside, target_is_directory=True)
    store.put(
        "escape",
        {"id": "escape", "status": "finished", "run_dir": str(symlink)},
    )

    hardlinked = _run(store, root, "hardlinked", age=100)
    os.link(hardlinked / "artifact.bin", tmp_path / "second-link")

    plan = engine.plan(RetentionPolicy(enabled=True, max_age_seconds=1))
    assert {"escape", "hardlinked"} <= set(plan.protected_run_ids)
    assert not plan.candidates


def test_nested_symlink_special_file_and_non_direct_paths_are_protected(
    tmp_path,
) -> None:
    engine, store, root = _engine(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("owner")
    linked = _run(store, root, "linked", age=100)
    (linked / "link").symlink_to(outside)

    special = _run(store, root, "special", age=100)
    os.mkfifo(special / "pipe")

    nested = root / "container" / "nested"
    nested.mkdir(parents=True)
    (nested / "artifact.bin").write_bytes(b"nested")
    store.put(
        "nested",
        {"id": "nested", "status": "finished", "run_dir": str(nested)},
    )

    plan = engine.plan(RetentionPolicy(enabled=True, max_age_seconds=1))

    assert {"linked", "special", "nested"} <= set(plan.protected_run_ids)
    assert not plan.candidates


def test_lexical_parent_traversal_is_rejected_before_path_resolution(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    _run(store, root, "old", age=100)
    (root / "unused").mkdir()
    lexical_parent = root / "unused" / ".." / "old"
    store.admin_update(
        "old",
        reason="lexical parent traversal fixture",
        run_dir=str(lexical_parent),
    )

    plan = engine.plan(RetentionPolicy(enabled=True, max_age_seconds=1))

    assert plan.candidates == ()
    assert plan.protected_run_ids == ("old",)
    assert (root / "old" / "artifact.bin").exists()


@pytest.mark.parametrize(
    ("bound", "value", "mutate"),
    [
        ("MAX_CANDIDATE_ENTRIES", 1, lambda run_dir: (run_dir / "extra").write_text("x")),
        ("MAX_CANDIDATE_BYTES", 1, lambda run_dir: None),
        (
            "MAX_CANDIDATE_DEPTH",
            0,
            lambda run_dir: (run_dir / "nested").mkdir(),
        ),
    ],
)
def test_candidate_traversal_bounds_fail_closed(
    tmp_path,
    monkeypatch,
    bound,
    value,
    mutate,
) -> None:
    engine, store, root = _engine(tmp_path)
    run_dir = _run(store, root, "bounded", age=100)
    mutate(run_dir)
    monkeypatch.setattr(engine, bound, value)

    plan = engine.plan(RetentionPolicy(enabled=True, max_age_seconds=1))

    assert plan.candidates == ()
    assert plan.protected_run_ids == ("bounded",)


def test_execution_deletes_exact_tree_and_writes_content_free_ledger(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    run_dir = _run(store, root, "old", age=100)
    nested = run_dir / "nested"
    nested.mkdir()
    evidence = nested / "evidence.bin"
    evidence.write_bytes(b"nested evidence")
    modified = time.time() - 100
    os.utime(evidence, (modified, modified))
    os.utime(nested, (modified, modified))
    os.utime(run_dir, (modified, modified))

    plan = engine.execute(
        RetentionPolicy(enabled=True, dry_run=False, max_age_seconds=1)
    )

    assert [item.run_id for item in plan.candidates] == ["old"]
    assert not run_dir.exists()
    assert store.get("old") is None
    records = [
        json.loads(line) for line in engine.ledger_path.read_text().splitlines()
    ]
    assert [record["state"] for record in records] == [
        "planned",
        "deleting",
        "deleted",
    ]
    assert all("path" not in record and "artifact" not in record for record in records)
    assert all(len(record["content_hash"]) == 64 for record in records)


def test_interrupted_tombstone_cleanup_is_idempotent(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    run_dir = _run(store, root, "old", age=100)
    [candidate] = engine.plan(
        RetentionPolicy(enabled=True, max_age_seconds=1)
    ).candidates
    engine._append_ledger("planned", candidate)
    tombstone = run_dir.with_name(f".lattice-delete-{candidate.deletion_id}")
    os.replace(run_dir, tombstone)

    engine.resume_interrupted()
    engine.resume_interrupted()

    assert not tombstone.exists()
    assert store.get("old") is None
    states = [
        json.loads(line)["state"]
        for line in engine.ledger_path.read_text().splitlines()
    ]
    assert states == ["planned", "deleting", "deleted"]


def test_crash_after_planned_event_before_rename_resumes_exact_tree(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    run_dir = _run(store, root, "old", age=100)
    [candidate] = engine.plan(
        RetentionPolicy(enabled=True, max_age_seconds=1)
    ).candidates
    engine._append_ledger("planned", candidate)

    engine.resume_interrupted()

    assert not run_dir.exists()
    assert store.get("old") is None
    assert [
        json.loads(line)["state"]
        for line in engine.ledger_path.read_text().splitlines()
    ] == ["planned", "deleting", "deleted"]


def test_crash_after_tree_removal_before_metadata_cleanup_resumes(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    run_dir = _run(store, root, "old", age=100)
    [candidate] = engine.plan(
        RetentionPolicy(enabled=True, max_age_seconds=1)
    ).candidates
    engine._append_ledger("planned", candidate)
    tombstone = run_dir.with_name(f".lattice-delete-{candidate.deletion_id}")
    os.replace(run_dir, tombstone)
    engine._append_ledger("deleting", candidate)
    tombstone.joinpath("artifact.bin").unlink()
    tombstone.rmdir()

    engine.resume_interrupted()

    assert store.get("old") is None
    assert [
        json.loads(line)["state"]
        for line in engine.ledger_path.read_text().splitlines()
    ] == ["planned", "deleting", "deleted"]


def test_partial_tombstone_cleanup_resumes_by_pinned_tree_identity(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    run_dir = _run(store, root, "old", age=100)
    [candidate] = engine.plan(
        RetentionPolicy(enabled=True, max_age_seconds=1)
    ).candidates
    engine._append_ledger("planned", candidate)
    tombstone = run_dir.with_name(f".lattice-delete-{candidate.deletion_id}")
    os.replace(run_dir, tombstone)
    engine._append_ledger("deleting", candidate)
    tombstone.joinpath("artifact.bin").unlink()

    engine.resume_interrupted()

    assert not tombstone.exists()
    assert store.get("old") is None
    assert [
        json.loads(line)["state"]
        for line in engine.ledger_path.read_text().splitlines()
    ] == ["planned", "deleting", "deleted"]


def test_interrupted_tombstone_is_reinspected_before_recursive_delete(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    run_dir = _run(store, root, "old", age=100)
    [candidate] = engine.plan(
        RetentionPolicy(enabled=True, max_age_seconds=1)
    ).candidates
    engine._append_ledger("planned", candidate)
    tombstone = run_dir.with_name(f".lattice-delete-{candidate.deletion_id}")
    os.replace(run_dir, tombstone)
    (tombstone / "artifact.bin").write_bytes(b"replacement")

    with pytest.raises(RetentionSafetyError, match="tombstone changed"):
        engine.resume_interrupted()

    assert tombstone.exists()
    assert store.get("old") is not None


def test_candidate_content_drift_fails_before_deletion(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    run_dir = _run(store, root, "old", age=100)
    [candidate] = engine.plan(
        RetentionPolicy(enabled=True, max_age_seconds=1)
    ).candidates
    (run_dir / "artifact.bin").write_bytes(b"changed")

    with pytest.raises(RetentionSafetyError, match="changed after"):
        engine._delete_candidate(candidate)
    assert run_dir.exists() and store.get("old") is not None


def test_fresh_deletion_rechecks_protection_added_after_planning(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    run_dir = _run(store, root, "old", age=100)
    [candidate] = engine.plan(
        RetentionPolicy(enabled=True, max_age_seconds=1)
    ).candidates
    store.admin_update("old", reason="late pin fixture", pinned=True)

    with pytest.raises(RetentionSafetyError, match="currently protected"):
        engine._delete_candidate(candidate)

    assert run_dir.exists()
    assert store.get("old") is not None
    assert not engine.ledger_path.exists()


@pytest.mark.parametrize(
    "updates",
    [
        pytest.param({"status": "running"}, id="active"),
        pytest.param({"status": "recovering"}, id="recovering"),
        pytest.param({"pinned": True}, id="pinned"),
        pytest.param({"approval": {"state": "pending"}}, id="approval"),
        pytest.param({"child_generations": ["generation-2"]}, id="child-generation"),
        pytest.param({"referenced_artifacts": ["sha256:abc"]}, id="artifact-reference"),
    ],
)
def test_resume_rechecks_record_protection_added_after_planning(
    tmp_path,
    updates,
) -> None:
    engine, store, root = _engine(tmp_path)
    run_dir = _run(store, root, "old", age=100)
    [candidate] = engine.plan(
        RetentionPolicy(enabled=True, max_age_seconds=1)
    ).candidates
    engine._append_ledger("planned", candidate)
    store.admin_update("old", reason="late protection fixture", **updates)

    with pytest.raises(RetentionSafetyError, match="currently protected"):
        engine.resume_interrupted()

    assert run_dir.exists()
    assert store.get("old") is not None
    assert [
        json.loads(line)["state"]
        for line in engine.ledger_path.read_text().splitlines()
    ] == ["planned"]


def test_resume_rechecks_protection_between_interrupted_transitions(
    tmp_path,
    monkeypatch,
) -> None:
    engine, store, root = _engine(tmp_path)
    run_dir = _run(store, root, "old", age=100)
    [candidate] = engine.plan(
        RetentionPolicy(enabled=True, max_age_seconds=1)
    ).candidates
    engine._append_ledger("planned", candidate)
    tombstone = run_dir.with_name(f".lattice-delete-{candidate.deletion_id}")
    os.replace(run_dir, tombstone)
    real_append = engine._append_raw_ledger

    def append_then_protect(record):
        real_append(record)
        if record["state"] == "deleting":
            store.admin_update("old", reason="transition pin fixture", pinned=True)

    monkeypatch.setattr(engine, "_append_raw_ledger", append_then_protect)

    with pytest.raises(RetentionSafetyError, match="currently protected"):
        engine.resume_interrupted()

    assert tombstone.joinpath("artifact.bin").exists()
    assert store.get("old")["pinned"] is True
    assert [
        json.loads(line)["state"]
        for line in engine.ledger_path.read_text().splitlines()
    ] == ["planned", "deleting"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("parent", "old", id="parent"),
        pytest.param("children", ["old"], id="children"),
        pytest.param("referenced_runs", ["old"], id="referenced-run"),
    ],
)
def test_resume_rechecks_cross_record_protection_added_after_planning(
    tmp_path,
    field,
    value,
) -> None:
    engine, store, root = _engine(tmp_path)
    run_dir = _run(store, root, "old", age=100)
    [candidate] = engine.plan(
        RetentionPolicy(enabled=True, max_age_seconds=1)
    ).candidates
    engine._append_ledger("planned", candidate)
    _run(store, root, "dependent")
    store.admin_update(
        "dependent",
        reason="late relationship fixture",
        **{field: value},
    )

    with pytest.raises(RetentionSafetyError, match="currently protected"):
        engine.resume_interrupted()

    assert run_dir.exists()
    assert store.get("old") is not None
    assert [
        json.loads(line)["state"]
        for line in engine.ledger_path.read_text().splitlines()
    ] == ["planned"]


def test_post_rename_content_swap_is_quarantined_not_recursively_deleted(
    tmp_path,
    monkeypatch,
) -> None:
    engine, store, root = _engine(tmp_path)
    _run(store, root, "old", age=100)
    [candidate] = engine.plan(
        RetentionPolicy(enabled=True, max_age_seconds=1)
    ).candidates
    real_rename = engine._rename_direct

    def rename_then_mutate(source, destination):
        real_rename(source, destination)
        (destination / "artifact.bin").write_bytes(b"replacement")

    monkeypatch.setattr(engine, "_rename_direct", rename_then_mutate)

    with pytest.raises(RetentionSafetyError, match="entering retention tombstone"):
        engine._delete_candidate(candidate)

    tombstone = root / f".lattice-delete-{candidate.deletion_id}"
    assert tombstone.exists()
    assert store.get("old") is not None
    assert [
        json.loads(line)["state"]
        for line in engine.ledger_path.read_text().splitlines()
    ] == ["planned"]


def test_tombstone_swap_after_deleting_event_preserves_replacement_owner_data(
    tmp_path,
    monkeypatch,
) -> None:
    engine, store, root = _engine(tmp_path)
    _run(store, root, "old", age=100)
    [candidate] = engine.plan(
        RetentionPolicy(enabled=True, max_age_seconds=1)
    ).candidates
    tombstone = root / f".lattice-delete-{candidate.deletion_id}"
    displaced = tmp_path / "displaced-retention-candidate"
    replacement_owner_file = tombstone / "owner.txt"
    real_append = engine._append_ledger

    def append_then_swap(state, current):
        real_append(state, current)
        if state == "deleting":
            os.replace(tombstone, displaced)
            tombstone.mkdir()
            replacement_owner_file.write_text("owner data")

    monkeypatch.setattr(engine, "_append_ledger", append_then_swap)

    with pytest.raises(RetentionSafetyError, match="tombstone identity changed"):
        engine._delete_candidate(candidate)

    assert replacement_owner_file.read_text() == "owner data"
    assert displaced.joinpath("artifact.bin").exists()
    assert store.get("old") is not None
    assert [
        json.loads(line)["state"]
        for line in engine.ledger_path.read_text().splitlines()
    ] == ["planned", "deleting"]


def test_final_tombstone_name_swap_cannot_false_complete_metadata(
    tmp_path,
    monkeypatch,
) -> None:
    engine, store, root = _engine(tmp_path)
    _run(store, root, "old", age=100)
    [candidate] = engine.plan(
        RetentionPolicy(enabled=True, max_age_seconds=1)
    ).candidates
    tombstone = root / f".lattice-delete-{candidate.deletion_id}"
    displaced = tmp_path / "displaced-empty-candidate"
    real_rmdir = engine._rmdir_entry
    swapped = False

    def swap_empty_replacement_before_rmdir(path, parent_descriptor):
        nonlocal swapped
        if path == tombstone.name and not swapped:
            swapped = True
            os.replace(tombstone, displaced)
            tombstone.mkdir()
        return real_rmdir(path, parent_descriptor)

    monkeypatch.setattr(
        engine,
        "_rmdir_entry",
        swap_empty_replacement_before_rmdir,
    )

    with pytest.raises(RetentionSafetyError, match="unlink was not inode-bound"):
        engine._delete_candidate(candidate)

    assert displaced.is_dir()
    assert store.get("old") is not None
    assert [
        json.loads(line)["state"]
        for line in engine.ledger_path.read_text().splitlines()
    ] == ["planned", "deleting"]


def test_root_replacement_after_identity_pin_fails_closed(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    _run(store, root, "old", age=100)
    engine._ensure_roots()
    displaced = tmp_path / "displaced-runs"
    os.replace(root, displaced)
    root.mkdir()
    replacement = root / "old"
    replacement.mkdir()
    (replacement / "artifact.bin").write_bytes(b"replacement")

    plan = engine.plan(RetentionPolicy(enabled=True, max_age_seconds=1))

    assert plan.candidates == ()
    assert plan.protected_run_ids == ("old",)
    assert replacement.exists()


def test_malformed_hash_bound_ledger_never_selects_a_tombstone_path(tmp_path) -> None:
    engine, _store, _root = _engine(tmp_path)
    engine.ledger_path.parent.mkdir(parents=True)
    engine.ledger_path.write_text(
        json.dumps(
            {
                "schema": engine.LEDGER_SCHEMA,
                "state": "planned",
                "deletion_id": "../not-a-content-hash",
                "run_id": "old",
                "run_id_hash": "0" * 64,
                "content_hash": "0" * 64,
                "tree_identity_hash": "0" * 64,
                "bytes": 1,
                "recorded_at": 1.0,
            }
        )
        + "\n"
    )

    with pytest.raises(RetentionSafetyError, match="hash"):
        engine.resume_interrupted()


def test_ledger_rejects_duplicate_or_reordered_transitions(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    _run(store, root, "old", age=100)
    [candidate] = engine.plan(
        RetentionPolicy(enabled=True, max_age_seconds=1)
    ).candidates
    engine._append_ledger("planned", candidate)

    with pytest.raises(RetentionSafetyError, match="transition"):
        engine._append_ledger("planned", candidate)


def test_ledger_symlink_is_rejected_without_touching_target(tmp_path) -> None:
    engine, store, root = _engine(tmp_path)
    _run(store, root, "old", age=100)
    [candidate] = engine.plan(
        RetentionPolicy(enabled=True, max_age_seconds=1)
    ).candidates
    target = tmp_path / "owner.txt"
    target.write_text("owner")
    engine.ledger_path.parent.mkdir(parents=True)
    engine.ledger_path.symlink_to(target)

    with pytest.raises(RetentionSafetyError, match="symbolic link"):
        engine._append_ledger("planned", candidate)

    assert target.read_text() == "owner"


def test_spawn_safe_job_guard_does_not_construct_store_when_disabled(tmp_path) -> None:
    store_path = tmp_path / "uncreated" / "index.json"
    ledger_path = tmp_path / "uncreated" / "ledger.jsonl"

    result = execute_retention_job(
        str(store_path),
        (str(tmp_path / "missing-root"),),
        str(ledger_path),
        RetentionPolicy(),
    )

    assert result["enabled"] is False
    assert result["candidates"] == []
    assert not store_path.parent.exists()


def test_spawn_safe_job_runs_as_a_managed_child_process(tmp_path) -> None:
    root = tmp_path / "runs"
    root.mkdir()
    store_path = tmp_path / "index.json"
    store = JobStore(store_path)
    run_dir = _run(store, root, "old", age=100)
    ledger_path = tmp_path / "retention" / "ledger.jsonl"
    context = multiprocessing.get_context("spawn")
    process = context.Process(
        target=execute_retention_job,
        args=(
            str(store_path),
            (str(root),),
            str(ledger_path),
            RetentionPolicy(enabled=True, dry_run=False, max_age_seconds=1),
        ),
    )

    process.start()
    process.join(10)
    if process.is_alive():
        process.kill()
        process.join(2)
        pytest.fail("retention child did not finish within its supervisor deadline")

    assert process.exitcode == 0
    assert not run_dir.exists()
    assert JobStore(store_path).get("old") is None
    assert [
        json.loads(line)["state"]
        for line in ledger_path.read_text().splitlines()
    ] == ["planned", "deleting", "deleted"]


def test_spawn_safe_job_forwards_bounded_jobstore_options(
    tmp_path,
    monkeypatch,
) -> None:
    root = tmp_path / "runs"
    root.mkdir()
    captured = {}

    class FakeStore:
        def __init__(self, path, **options):
            captured["path"] = path
            captured["options"] = options

        @staticmethod
        def all_records():
            return []

    monkeypatch.setattr(retention_module, "JobStore", FakeStore)
    result = execute_retention_job(
        str(tmp_path / "index.json"),
        (str(root),),
        str(tmp_path / "ledger.jsonl"),
        RetentionPolicy(enabled=True, dry_run=True, max_age_seconds=1),
        {
            "max_index_bytes": 64 * 1024 * 1024,
            "max_record_bytes": 512 * 1024,
        },
    )

    assert result["total_terminal_runs"] == 0
    assert captured == {
        "path": tmp_path / "index.json",
        "options": {
            "max_index_bytes": 64 * 1024 * 1024,
            "max_record_bytes": 512 * 1024,
        },
    }


def test_policy_rejects_non_finite_or_unrepresentable_age_bounds() -> None:
    for value in (float("inf"), float("nan"), 10**10_000):
        with pytest.raises(ValueError, match="positive and finite"):
            RetentionPolicy(enabled=True, max_age_seconds=value)
