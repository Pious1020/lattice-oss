from __future__ import annotations

from design_state.bundle import export_bundle, write_bundle, load_bundle, import_into_store
from design_state.models import Component, Requirement, Transform
from design_state.store import StateStore


def test_export_bundle():
    req = Requirement(id="req-0001", text="Lightweight", kind="geometric")
    cmp = Component(id="cmp-plate", name="Plate", kind="reference")
    xf = Transform(id="xf-plate", translation_mm=(1.0, 2.0, 3.0))

    # Test sorting by id: cmp-plate, req-0001, xf-plate
    # Note that alphabetical order: cmp-plate < req-0001 < xf-plate
    entities = [xf, req, cmp]
    meta = {"author": "test-agent", "version": "1.0"}

    bundle = export_bundle(entities, meta)

    assert bundle["lattice_bundle"] == 1
    assert bundle["meta"] == meta
    assert len(bundle["entities"]) == 3
    assert bundle["entities"][0]["id"] == "cmp-plate"
    assert bundle["entities"][1]["id"] == "req-0001"
    assert bundle["entities"][2]["id"] == "xf-plate"


def test_round_trip_equality(tmp_path):
    req = Requirement(id="req-0001", text="Lightweight", kind="geometric")
    cmp = Component(id="cmp-plate", name="Plate", kind="reference")
    xf = Transform(id="xf-plate", translation_mm=(1.0, 2.0, 3.0))

    entities = [xf, req, cmp]
    meta = {"job": "bracket-design"}
    path = tmp_path / "bundle.json"

    write_bundle(path, entities, meta)
    loaded_entities, loaded_meta = load_bundle(path)

    assert loaded_meta == meta
    assert len(loaded_entities) == 3
    # Check they were parsed correctly back into entities and are equal
    # Since load_bundle returns sorted entities, we sort the original entities to match
    sorted_originals = sorted(entities, key=lambda e: e.id)
    for original, loaded in zip(sorted_originals, loaded_entities):
        assert original == loaded


def test_determinism(tmp_path):
    req = Requirement(id="req-0001", text="Lightweight", kind="geometric")
    cmp = Component(id="cmp-plate", name="Plate", kind="reference")
    xf = Transform(id="xf-plate", translation_mm=(1.0, 2.0, 3.0))

    # Write order 1: xf, req, cmp
    path1 = tmp_path / "bundle1.json"
    write_bundle(path1, [xf, req, cmp], {"foo": "bar"})

    # Write order 2: cmp, xf, req
    path2 = tmp_path / "bundle2.json"
    write_bundle(path2, [cmp, xf, req], {"foo": "bar"})

    # The file bytes must be exactly identical
    assert path1.read_bytes() == path2.read_bytes()


def test_store_import_creates_version(tmp_path):
    req = Requirement(id="req-0001", text="Lightweight", kind="geometric")
    cmp = Component(id="cmp-plate", name="Plate", kind="reference")
    xf = Transform(id="xf-plate", translation_mm=(1.0, 2.0, 3.0))

    entities = [xf, req, cmp]
    bundle_path = tmp_path / "bundle.json"
    write_bundle(bundle_path, entities, {"import": True})

    store_root = tmp_path / "store"
    store = StateStore(store_root)

    # Initial state should have no head
    assert store.head() is None

    # Import the bundle
    import_into_store(store, bundle_path)

    # Verify entities are saved in the store
    assert store.exists("req-0001")
    assert store.exists("cmp-plate")
    assert store.exists("xf-plate")

    assert store.load("req-0001") == req
    assert store.load("cmp-plate") == cmp
    assert store.load("xf-plate") == xf

    # Verify a version is created and committed
    head = store.head()
    assert head is not None
    assert head.id == "ver-0000"
    assert head.message == "import bundle"
    assert set(head.changed_entities) == {"req-0001", "cmp-plate", "xf-plate"}
