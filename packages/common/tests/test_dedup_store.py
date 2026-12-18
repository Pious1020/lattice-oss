import pytest
from pathlib import Path
from common.dedup_store import DedupStore

def test_dedup_store(tmp_path):
    store = DedupStore(tmp_path)
    
    data = b"hello world"
    res1 = store.put(data, "test.txt")
    
    assert res1["sha256"] == "b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9"
    assert res1["name"] == "test.txt"
    assert res1["deduped"] is False
    assert isinstance(res1["path"], Path)
    assert res1["path"].exists()
    
    # Store identical bytes again
    res2 = store.put(data, "test2.txt")
    assert res2["sha256"] == res1["sha256"]
    assert res2["name"] == "test2.txt"
    assert res2["deduped"] is True
    assert res2["path"] == res1["path"]
    
    # Check that get() round-trips bytes
    retrieved = store.get(res1["sha256"])
    assert retrieved == data
    
    # Check unknown sha256 raises KeyError
    with pytest.raises(KeyError):
        store.get("nonexistent")
