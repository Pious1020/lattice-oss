from __future__ import annotations

import pytest

from cad_runner.containment import ContainmentCapabilities

from recipe_library import (
    DuplicateRecipe,
    RecipeAdmissionGate,
    RecipeStore,
    RecipeStoreError,
    hand_authored_fixtures,
)


def test_store_bytes_are_deterministic_and_hash_verified(tmp_path) -> None:
    record = hand_authored_fixtures()[0]
    store = RecipeStore(tmp_path / "recipes")
    store.put_quarantined(record)
    path = tmp_path / "recipes" / "records" / f"{record.recipe_id}.json"
    first = path.read_bytes()
    assert first.endswith(b"\n")
    assert b'": ' not in first
    assert store.get(record.recipe_id) == record
    assert path.read_bytes() == first

    path.write_bytes(first.replace(b"Local box fixture", b"Local bax fixture"))
    with pytest.raises(RecipeStoreError, match="hash mismatch"):
        store.get(record.recipe_id)


def test_duplicate_recipe_is_rejected_without_overwrite(tmp_path) -> None:
    record = hand_authored_fixtures()[0]
    store = RecipeStore(tmp_path)
    store.put_quarantined(record)
    with pytest.raises(DuplicateRecipe):
        store.put_quarantined(record)


def test_rejected_gate_reasons_persist_in_canonical_order(tmp_path) -> None:
    record = hand_authored_fixtures()[0]
    store = RecipeStore(tmp_path)
    store.put_quarantined(record)
    weak = ContainmentCapabilities(
        platform="TestOS",
        backend="test-weak",
        resource_limits=True,
        network_enforced=True,
        filesystem_write_enforced=False,
        process_limit_enforced=True,
        strong_untrusted=False,
    )
    decision = RecipeAdmissionGate(capability_detector=lambda: weak).evaluate(record)
    rejected = store.record_rejection(record.recipe_id, decision)
    assert rejected.admission_status == "rejected"
    assert rejected.rejection_reasons == tuple(sorted(decision.reasons))
    assert store.get(record.recipe_id) == rejected


def test_unicode_normalized_filename_alias_fails_closed(tmp_path) -> None:
    record = hand_authored_fixtures()[0]
    store = RecipeStore(tmp_path)
    store.put_quarantined(record)
    (tmp_path / "records" / "ｒｃｐ-local-box.json").write_text("{}", encoding="utf-8")
    with pytest.raises(RecipeStoreError, match="collision"):
        store.list()


def test_casefolded_noncanonical_filename_fails_closed(tmp_path) -> None:
    store = RecipeStore(tmp_path)
    (tmp_path / "records" / "RCP-OTHER.json").write_text("{}", encoding="utf-8")
    with pytest.raises(RecipeStoreError, match="non-canonical"):
        store.list()


def test_path_traversal_and_unexpected_entries_fail_closed(tmp_path) -> None:
    store = RecipeStore(tmp_path)
    with pytest.raises(RecipeStoreError, match="canonical"):
        store.get("../rcp-escape")
    (tmp_path / "records" / "notes.txt").write_text("not a recipe", encoding="utf-8")
    with pytest.raises(RecipeStoreError, match="unexpected"):
        store.list()


def test_symlink_entries_and_symlink_root_are_rejected(tmp_path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    root_link = tmp_path / "root-link"
    root_link.symlink_to(target, target_is_directory=True)
    with pytest.raises(RecipeStoreError, match="root.*symlink"):
        RecipeStore(root_link)

    store = RecipeStore(tmp_path / "store")
    external = tmp_path / "external.json"
    external.write_text("{}", encoding="utf-8")
    (store.records_dir / "rcp-symlink.json").symlink_to(external)
    with pytest.raises(RecipeStoreError, match="symlink entry"):
        store.list()
