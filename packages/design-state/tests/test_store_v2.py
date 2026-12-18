import pytest
from design_state.models import Transform
from design_state.store import StateStore, StoreLockedError


def test_by_type_index(tmp_path):
    store = StateStore(tmp_path)
    t1 = Transform(id="xf-1", translation_mm=(1.0, 0.0, 0.0))
    t2 = Transform(id="xf-2", translation_mm=(2.0, 0.0, 0.0))

    store.save(t1)

    transforms = store.by_type("transform")
    assert len(transforms) == 1
    assert transforms[0].id == "xf-1"

    store.save(t2)
    transforms = store.by_type("transform")
    assert len(transforms) == 2
    ids = {t.id for t in transforms}
    assert ids == {"xf-1", "xf-2"}


def test_store_lock_advisory(tmp_path):
    store = StateStore(tmp_path)
    lock_path = tmp_path / ".lock"

    # Normal lock
    with store.lock():
        held = lock_path.stat()

        # Second lock raises
        with pytest.raises(StoreLockedError):
            with store.lock():
                pass

    # The inode persists so every process coordinates on the same kernel lock.
    released = lock_path.stat()
    assert (released.st_dev, released.st_ino) == (held.st_dev, held.st_ino)

    # Exceptions release the kernel lock without replacing its inode.
    try:
        with store.lock():
            raise ValueError("Test error")
    except ValueError:
        pass

    reacquired = lock_path.stat()
    assert (reacquired.st_dev, reacquired.st_ino) == (held.st_dev, held.st_ino)


def test_save_many_roundtrips(tmp_path):
    store = StateStore(tmp_path)
    t1 = Transform(id="xf-1", translation_mm=(1.0, 0.0, 0.0))
    t2 = Transform(id="xf-2", translation_mm=(2.0, 0.0, 0.0))

    store.save_many([t1, t2])

    transforms = store.by_type("transform")
    assert len(transforms) == 2

    assert store.load("xf-1").translation_mm == (1.0, 0.0, 0.0)
    assert store.load("xf-2").translation_mm == (2.0, 0.0, 0.0)


def test_save_atomic_success_details(tmp_path):
    from pathlib import Path

    store = StateStore(tmp_path)
    t = Transform(id="xf-1", translation_mm=(1.0, 0.0, 0.0))

    import os

    original_replace = os.replace
    called = []

    def mock_replace(src, dst):
        called.append((src, dst))
        src_path = Path(src)
        assert src_path.exists()
        assert src_path.name.startswith(".xf-1.json.tmp")
        assert not Path(dst).exists()
        original_replace(src, dst)

    import unittest.mock

    with unittest.mock.patch("os.replace", side_effect=mock_replace):
        store.save(t)

    assert len(called) == 1
    assert store.load("xf-1").translation_mm == (1.0, 0.0, 0.0)


def test_save_atomic_update_success_details(tmp_path):
    from pathlib import Path

    store = StateStore(tmp_path)
    t = Transform(id="xf-1", translation_mm=(1.0, 0.0, 0.0))
    store.save(t)

    t_updated = Transform(id="xf-1", translation_mm=(3.0, 0.0, 0.0))

    import os

    original_replace = os.replace
    called = []

    def mock_replace(src, dst):
        called.append((src, dst))
        src_path = Path(src)
        dst_path = Path(dst)
        assert src_path.exists()
        assert dst_path.exists()
        import json

        with open(dst_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            assert data["translation_mm"] == [1.0, 0.0, 0.0]
        original_replace(src, dst)

    import unittest.mock

    with unittest.mock.patch("os.replace", side_effect=mock_replace):
        store.save(t_updated)

    assert len(called) == 1
    assert store.load("xf-1").translation_mm == (3.0, 0.0, 0.0)


def test_save_atomic_failure_during_write(tmp_path):
    store = StateStore(tmp_path)
    t = Transform(id="xf-1", translation_mm=(1.0, 0.0, 0.0))
    store.save(t)

    t_updated = Transform(id="xf-1", translation_mm=(3.0, 0.0, 0.0))

    import unittest.mock

    with unittest.mock.patch("builtins.open", side_effect=IOError("Disk full / Write error")):
        with pytest.raises(IOError):
            store.save(t_updated)

    assert store.load("xf-1").translation_mm == (1.0, 0.0, 0.0)
    temp_files = list((tmp_path / "entities").glob(".*.tmp"))
    assert len(temp_files) == 0


def test_save_atomic_failure_during_replace(tmp_path):
    store = StateStore(tmp_path)
    t = Transform(id="xf-1", translation_mm=(1.0, 0.0, 0.0))
    store.save(t)

    t_updated = Transform(id="xf-1", translation_mm=(3.0, 0.0, 0.0))

    import unittest.mock

    with unittest.mock.patch("os.replace", side_effect=PermissionError("Permission denied")):
        with pytest.raises(PermissionError):
            store.save(t_updated)

    assert store.load("xf-1").translation_mm == (1.0, 0.0, 0.0)
    temp_files = list((tmp_path / "entities").glob(".*.tmp"))
    assert len(temp_files) == 0


def test_save_many_atomic_success_details(tmp_path):
    from pathlib import Path

    store = StateStore(tmp_path)
    t1 = Transform(id="xf-1", translation_mm=(1.0, 0.0, 0.0))
    t2 = Transform(id="xf-2", translation_mm=(2.0, 0.0, 0.0))

    import os

    original_replace = os.replace
    called = []

    def mock_replace(src, dst):
        called.append((src, dst))
        assert Path(src).exists()
        original_replace(src, dst)

    import unittest.mock

    with unittest.mock.patch("os.replace", side_effect=mock_replace):
        store.save_many([t1, t2])

    assert len(called) == 2
    assert store.load("xf-1").translation_mm == (1.0, 0.0, 0.0)
    assert store.load("xf-2").translation_mm == (2.0, 0.0, 0.0)


def test_save_many_atomic_failure_during_write(tmp_path):
    store = StateStore(tmp_path)
    t1 = Transform(id="xf-1", translation_mm=(1.0, 0.0, 0.0))
    t2 = Transform(id="xf-2", translation_mm=(2.0, 0.0, 0.0))
    store.save_many([t1, t2])

    t1_updated = Transform(id="xf-1", translation_mm=(3.0, 0.0, 0.0))
    t2_updated = Transform(id="xf-2", translation_mm=(4.0, 0.0, 0.0))

    import builtins

    original_open = builtins.open

    def mock_open(file, mode="r", *args, **kwargs):
        if "xf-2" in str(file) and "w" in mode:
            raise IOError("Write error on second file")
        return original_open(file, mode, *args, **kwargs)

    import unittest.mock

    with unittest.mock.patch("builtins.open", side_effect=mock_open):
        with pytest.raises(IOError):
            store.save_many([t1_updated, t2_updated])

    assert store.load("xf-1").translation_mm == (1.0, 0.0, 0.0)
    assert store.load("xf-2").translation_mm == (2.0, 0.0, 0.0)
    temp_files = list((tmp_path / "entities").glob(".*.tmp"))
    assert len(temp_files) == 0


def test_save_many_atomic_failure_during_replace(tmp_path):
    store = StateStore(tmp_path)
    t1 = Transform(id="xf-1", translation_mm=(1.0, 0.0, 0.0))
    t2 = Transform(id="xf-2", translation_mm=(2.0, 0.0, 0.0))
    store.save_many([t1, t2])

    t1_updated = Transform(id="xf-1", translation_mm=(3.0, 0.0, 0.0))
    t2_updated = Transform(id="xf-2", translation_mm=(4.0, 0.0, 0.0))

    import os

    original_replace = os.replace

    def mock_replace(src, dst):
        if "xf-2" in str(dst):
            raise PermissionError("Permission error on second replace")
        return original_replace(src, dst)

    import unittest.mock

    with unittest.mock.patch("os.replace", side_effect=mock_replace):
        with pytest.raises(PermissionError):
            store.save_many([t1_updated, t2_updated])

    assert store.load("xf-1").translation_mm == (3.0, 0.0, 0.0)
    assert store.load("xf-2").translation_mm == (2.0, 0.0, 0.0)
    temp_files = list((tmp_path / "entities").glob(".*.tmp"))
    assert len(temp_files) == 0
