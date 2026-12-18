"""Focused crash-recovery contract for restoring an immutable generation to head."""

import json
import os
from pathlib import Path

import pytest
from common.version import ENGINE_VERSION
from design_state.models import Transform, Version
from design_state.store import StateStore


def _commit(store: StateStore, entity_id: str, x_mm: float, message: str):
    store.save(Transform(id=entity_id, translation_mm=(x_mm, 0.0, 0.0)))
    return store.commit(message=message, changed=[entity_id])


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_restore_head_exactly_reinstates_snapshot_and_prunes_mutable_tail(tmp_path):
    store = StateStore(tmp_path)
    version = _commit(store, "xf-1", 1.0, "checkpoint")
    generation_dir = tmp_path / "generations" / version.id
    generation_before = _tree_bytes(generation_dir)
    expected_head = _tree_bytes(generation_dir / "entities")

    # Model a crash after the checkpoint: the mutable head contains both an
    # overwritten checkpoint entity and a never-committed tail entity.
    store.save(Transform(id="xf-1", translation_mm=(99.0, 0.0, 0.0)))
    store.save(Transform(id="xf-tail", translation_mm=(2.0, 0.0, 0.0)))
    assert store.exists("xf-tail")

    store.restore_head(version.id)

    assert _tree_bytes(tmp_path / "entities") == expected_head
    assert store.load("xf-1").translation_mm == (1.0, 0.0, 0.0)
    assert not store.exists("xf-tail")
    # Recovery reads a generation; it must never rewrite its manifest or bytes.
    assert _tree_bytes(generation_dir) == generation_before


def test_restore_head_is_idempotent_and_invalidates_the_type_index(tmp_path):
    store = StateStore(tmp_path)
    version = _commit(store, "xf-1", 1.0, "checkpoint")
    store.save(Transform(id="xf-tail", translation_mm=(2.0, 0.0, 0.0)))
    assert {entity.id for entity in store.by_type("transform")} == {
        "xf-1",
        "xf-tail",
    }

    store.restore_head(version.id)
    first_restore = _tree_bytes(tmp_path / "entities")
    assert {entity.id for entity in store.by_type("transform")} == {"xf-1"}

    store.restore_head(version.id)
    assert _tree_bytes(tmp_path / "entities") == first_restore
    assert {entity.id for entity in store.by_type("transform")} == {"xf-1"}


@pytest.mark.parametrize("version_id", ["ver-4242", "ver-0099"])
def test_restore_head_rejects_missing_or_incomplete_generation(tmp_path, version_id):
    store = StateStore(tmp_path)
    if version_id == "ver-0099":
        generation = tmp_path / "generations" / version_id
        (generation / "entities").mkdir(parents=True)
        (generation / "MANIFEST.json").write_text(
            json.dumps(
                {
                    "schema": store.GENERATION_SCHEMA,
                    "version": version_id,
                    "engine_version": ENGINE_VERSION,
                    "entity_ids": [],
                    "complete": False,
                }
            )
        )

    with pytest.raises(KeyError, match="complete generation"):
        store.restore_head(version_id)


def test_restore_head_rejects_engine_incompatible_generation_without_touching_head(
    tmp_path,
):
    store = StateStore(tmp_path)
    version = _commit(store, "xf-1", 1.0, "checkpoint")
    store.save(Transform(id="xf-tail", translation_mm=(2.0, 0.0, 0.0)))
    head_before = _tree_bytes(tmp_path / "entities")

    manifest_path = tmp_path / "generations" / version.id / "MANIFEST.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["engine_version"] = "99.0.0-incompatible"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    generation_before = _tree_bytes(tmp_path / "generations" / version.id)

    with pytest.raises(ValueError, match="engine"):
        store.restore_head(version.id)

    assert _tree_bytes(tmp_path / "entities") == head_before
    assert _tree_bytes(tmp_path / "generations" / version.id) == generation_before


def test_restore_head_rejects_manifest_entity_mismatch_without_touching_head(tmp_path):
    store = StateStore(tmp_path)
    version = _commit(store, "xf-1", 1.0, "checkpoint")
    store.save(Transform(id="xf-tail", translation_mm=(2.0, 0.0, 0.0)))
    head_before = _tree_bytes(tmp_path / "entities")

    manifest_path = tmp_path / "generations" / version.id / "MANIFEST.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["entity_ids"].append("xf-ghost")
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    generation_before = _tree_bytes(tmp_path / "generations" / version.id)

    with pytest.raises(ValueError, match="entit"):
        store.restore_head(version.id)

    assert _tree_bytes(tmp_path / "entities") == head_before
    assert _tree_bytes(tmp_path / "generations" / version.id) == generation_before


def test_restore_head_failed_atomic_swap_leaves_original_head_visible(
    tmp_path, monkeypatch
):
    store = StateStore(tmp_path)
    version = _commit(store, "xf-1", 1.0, "checkpoint")
    store.save(Transform(id="xf-1", translation_mm=(9.0, 0.0, 0.0)))
    store.save(Transform(id="xf-tail", translation_mm=(2.0, 0.0, 0.0)))
    head_before = _tree_bytes(tmp_path / "entities")
    generation_dir = tmp_path / "generations" / version.id
    generation_before = _tree_bytes(generation_dir)

    real_replace = os.replace
    failed = False

    def fail_first_swap_to_head(src, dst):
        nonlocal failed
        if Path(dst) == tmp_path / "entities" and not failed:
            failed = True
            raise OSError("simulated crash during head swap")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_first_swap_to_head)
    with pytest.raises(OSError, match="simulated crash"):
        store.restore_head(version.id)

    assert _tree_bytes(tmp_path / "entities") == head_before
    assert _tree_bytes(generation_dir) == generation_before


def test_first_commit_after_restore_uses_exact_checkpoint_parent(tmp_path):
    store = StateStore(tmp_path)
    checkpoint = _commit(store, "xf-1", 1.0, "checkpoint")
    abandoned_tail = _commit(store, "xf-tail", 2.0, "complete but not resumable tail")

    store.restore_head(checkpoint.id)
    resumed = _commit(store, "xf-resumed", 3.0, "resumed work")

    assert resumed.id != abandoned_tail.id
    assert store.generation_manifest(resumed.id)["parent"] == checkpoint.id
    assert not store.exists("xf-tail")


def test_commit_skips_unpublished_version_log_tail_for_parentage(tmp_path):
    store = StateStore(tmp_path)
    checkpoint = _commit(store, "xf-1", 1.0, "checkpoint")
    abandoned = Version(
        id="ver-0001",
        parent=checkpoint.id,
        created_at="2026-07-11T00:00:00+00:00",
        author={"kind": "test"},
        message="appended before process loss",
        changed_entities=["xf-tail"],
        state_hash=store.state_hash(),
    )
    with (tmp_path / "versions.jsonl").open("a", encoding="utf-8") as log:
        log.write(abandoned.model_dump_json() + "\n")

    resumed = _commit(store, "xf-resumed", 3.0, "retry after crash")

    assert resumed.id == "ver-0002"
    assert store.generation_manifest(resumed.id)["parent"] == checkpoint.id
    assert store.generation_manifest(abandoned.id) is None


def test_commit_repairs_torn_final_log_record_and_fsync_safe_id(tmp_path):
    store = StateStore(tmp_path)
    checkpoint = _commit(store, "xf-1", 1.0, "checkpoint")
    with (tmp_path / "versions.jsonl").open("ab") as log:
        log.write(b'{"id":"ver-0001"')

    resumed = _commit(store, "xf-resumed", 2.0, "retry torn log")

    assert resumed.id == "ver-0001"
    assert store.generation_manifest(resumed.id)["parent"] == checkpoint.id
    assert store.head().id == resumed.id


def test_generation_ids_survive_lost_version_log(tmp_path):
    store = StateStore(tmp_path)
    checkpoint = _commit(store, "xf-1", 1.0, "checkpoint")
    (tmp_path / "versions.jsonl").unlink()

    resumed = _commit(store, "xf-resumed", 2.0, "retry lost log")

    assert resumed.id == "ver-0001"
    assert store.generation_manifest(resumed.id)["parent"] == checkpoint.id
