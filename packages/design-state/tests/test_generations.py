"""CP-01: immutable, crash-safe design-state generations.

Covers the required behaviors: successful publish, interrupted write, failed
replace, recovery, parent linkage, immutability, and resume selection of the
latest complete compatible generation.
"""

import json

import pytest
from common.version import ENGINE_VERSION
from design_state.models import Transform
from design_state.store import StateStore


def _commit(store, tid, x, message):
    store.save(Transform(id=tid, translation_mm=(x, 0.0, 0.0)))
    return store.commit(message=message, changed=[tid])


def test_commit_publishes_complete_generation(tmp_path):
    store = StateStore(tmp_path)
    ver = _commit(store, "xf-1", 1.0, "first")

    gen_dir = tmp_path / "generations" / ver.id
    assert gen_dir.is_dir()
    manifest = store.generation_manifest(ver.id)
    assert manifest is not None
    assert manifest["complete"] is True
    assert manifest["version"] == ver.id
    assert manifest["engine_version"] == ENGINE_VERSION
    # Snapshot holds the entity content committed at that generation.
    restored = {e.id: e for e in store.restore_generation(ver.id)}
    assert "xf-1" in restored
    assert restored["xf-1"].translation_mm == (1.0, 0.0, 0.0)


def test_parent_linkage_is_explicit(tmp_path):
    store = StateStore(tmp_path)
    v1 = _commit(store, "xf-1", 1.0, "first")
    v2 = _commit(store, "xf-2", 2.0, "second")

    assert store.generation_manifest(v1.id)["parent"] is None
    assert store.generation_manifest(v2.id)["parent"] == v1.id
    assert store.generations() == [v1.id, v2.id]
    assert store.latest_generation()["version"] == v2.id


def test_prior_generations_are_immutable(tmp_path):
    store = StateStore(tmp_path)
    v1 = _commit(store, "xf-1", 1.0, "first")
    # Mutate the live head after v1 is published.
    store.save(Transform(id="xf-1", translation_mm=(9.0, 0.0, 0.0)))
    _commit(store, "xf-2", 2.0, "second")

    # The v1 snapshot still reflects the original value, not the later mutation.
    restored = {e.id: e for e in store.restore_generation(v1.id)}
    assert restored["xf-1"].translation_mm == (1.0, 0.0, 0.0)


def test_one_entity_id_being_a_prefix_of_another_still_verifies(tmp_path):
    """Verification must compare which entities exist, not what order they list in.

    The manifest declares `sorted(entity_ids)`, which orders bare ids. Verification
    re-derives that same ordering from `sorted(glob("*.json"))`, which orders file
    names. The two disagree whenever one id is a strict prefix of another and the
    extra characters begin below `.` -- `-` is 0x2D and `.` is 0x2E, so `xf-a` and
    `xf-a-2` are enough to split them. Ordering was never the invariant this check
    meant to hold; the hash manifest immediately below it already compares as a set.
    """

    store = StateStore(tmp_path)
    store.save(Transform(id="xf-a", translation_mm=(1.0, 0.0, 0.0)))
    store.save(Transform(id="xf-a-2", translation_mm=(2.0, 0.0, 0.0)))
    ver = store.commit(message="prefix siblings", changed=["xf-a", "xf-a-2"])

    entities = tmp_path / "generations" / ver.id / "entities"
    declared = sorted(store.generation_manifest(ver.id)["entity_ids"])
    in_file_order = [path.stem for path in sorted(entities.glob("*.json"))]
    assert declared != in_file_order, (
        "fixture no longer reproduces the divergent ordering it exists to pin"
    )

    restored = {entity.id for entity in store.verify_generation(ver.id)}
    assert {"xf-a", "xf-a-2"} <= restored


def test_republish_does_not_overwrite(tmp_path):
    store = StateStore(tmp_path)
    v1 = _commit(store, "xf-1", 1.0, "first")
    original = (tmp_path / "generations" / v1.id / "entities" / "xf-1.json").read_bytes()

    # Attempt to republish the same version id after mutating the live head.
    store.save(Transform(id="xf-1", translation_mm=(9.0, 0.0, 0.0)))
    with pytest.raises(ValueError, match="different content"):
        store.publish_generation(v1)

    after = (tmp_path / "generations" / v1.id / "entities" / "xf-1.json").read_bytes()
    assert after == original


def test_failed_replace_exposes_no_mixed_generation(tmp_path, monkeypatch):
    store = StateStore(tmp_path)
    v1 = _commit(store, "xf-1", 1.0, "first")
    store.save(Transform(id="xf-2", translation_mm=(2.0, 0.0, 0.0)))
    next_id = "ver-0001"

    ver = type(v1)(
        id=next_id,
        parent=v1.id,
        created_at="2026-07-10T00:00:00+00:00",
        author={"kind": "test"},
        message="doomed",
        changed_entities=["xf-2"],
        state_hash=store.state_hash(),
    )
    # Publication snapshots must contain their exact self-describing Version
    # record before the atomic generation rename is attempted.
    store.save(ver)

    import os as _os

    def boom(src, dst):
        raise OSError("simulated crash during atomic publish")

    monkeypatch.setattr(_os, "replace", boom)
    with pytest.raises(OSError):
        store.publish_generation(ver)
    monkeypatch.undo()

    # No visible generation for the failed publish; latest stays at v1.
    assert store.generation_manifest(next_id) is None
    assert next_id not in store.generations()
    assert store.latest_generation()["version"] == v1.id
    # Live entities remain intact and readable.
    assert store.exists("xf-2")


def test_recovery_sweeps_partial_and_keeps_complete(tmp_path):
    store = StateStore(tmp_path)
    v1 = _commit(store, "xf-1", 1.0, "first")

    # Simulate an interrupted write: a leftover ".partial" working dir plus a
    # bogus incomplete generation dir with complete=false.
    gens = tmp_path / "generations"
    partial = gens / ".ver-0099.partial"
    (partial / "entities").mkdir(parents=True)
    (partial / "MANIFEST.json").write_text(json.dumps({"complete": True, "version": "ver-0099"}))

    incomplete = gens / "ver-0098"
    (incomplete / "entities").mkdir(parents=True)
    (incomplete / "MANIFEST.json").write_text(json.dumps({"complete": False}))

    # Re-open the store: recovery runs on init.
    store2 = StateStore(tmp_path)
    assert not partial.exists()  # partial swept
    assert store2.generation_manifest("ver-0098") is None  # incomplete ignored
    assert store2.generations() == [v1.id]
    assert store2.latest_generation()["version"] == v1.id


def test_latest_generation_filters_by_engine(tmp_path):
    store = StateStore(tmp_path)
    v1 = _commit(store, "xf-1", 1.0, "first")

    assert store.latest_generation(engine_version=ENGINE_VERSION)["version"] == v1.id
    assert store.latest_generation(engine_version="99.0.0-incompatible") is None


def test_restore_missing_generation_raises(tmp_path):
    store = StateStore(tmp_path)
    with pytest.raises(KeyError):
        store.restore_generation("ver-4242")
