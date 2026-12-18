import pytest
from pathlib import Path
from common.artifacts import ArtifactPathResolver

def test_resolve_valid_relative_paths():
    resolver = ArtifactPathResolver()
    
    # Simple relative path
    assert resolver.resolve("foo/bar") == Path("foo/bar")
    
    # Path with redundant dots
    assert resolver.resolve("foo/./bar") == Path("foo/bar")
    
    # Path with internal traversal that stays within bounds
    assert resolver.resolve("foo/bar/../baz") == Path("foo/baz")
    
    # Deep nested path
    assert resolver.resolve("a/b/c/d") == Path("a/b/c/d")

def test_resolve_reject_absolute_paths():
    resolver = ArtifactPathResolver()
    
    with pytest.raises(ValueError, match="Absolute paths are rejected"):
        resolver.resolve("/absolute/path")
        
    with pytest.raises(ValueError, match="Absolute paths are rejected"):
        resolver.resolve("/")

def test_resolve_reject_traversal_paths():
    resolver = ArtifactPathResolver()
    
    # Traversal escaping the root at the start
    with pytest.raises(ValueError, match="Traversal or absolute paths are rejected"):
        resolver.resolve("../outside")
        
    # Traversal escaping the root later
    with pytest.raises(ValueError, match="Traversal or absolute paths are rejected"):
        resolver.resolve("foo/../../bar")
        
    # Just traversal
    with pytest.raises(ValueError, match="Traversal or absolute paths are rejected"):
        resolver.resolve("..")

def test_resolve_with_base_dir(tmp_path):
    base_dir = tmp_path / "workspace"
    base_dir.mkdir()
    
    resolver = ArtifactPathResolver(base_dir=base_dir)
    
    # Valid relative path resolution
    resolved = resolver.resolve("foo/bar")
    assert resolved == base_dir / "foo" / "bar"
    
    # Normalized path round-trip check
    assert resolved.relative_to(base_dir) == Path("foo/bar")
    
    # Rejecting absolute path with base_dir
    with pytest.raises(ValueError, match="Absolute paths are rejected"):
        resolver.resolve("/absolute/path")
        
    # Rejecting traversal path that escapes base_dir
    with pytest.raises(ValueError, match="Traversal or absolute paths are rejected|escaped"):
        resolver.resolve("../outside")
        
    with pytest.raises(ValueError, match="Traversal or absolute paths are rejected|escaped"):
        resolver.resolve("foo/../../bar")
