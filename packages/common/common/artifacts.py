import os
from pathlib import Path

class ArtifactPathResolver:
    """
    A relative-only artifact path resolver that round-trips normalized paths
    and rejects absolute or traversal paths.
    """
    def __init__(self, base_dir: str | Path | None = None):
        if base_dir is not None:
            self.base_dir = Path(base_dir).resolve()
        else:
            self.base_dir = None

    def resolve(self, path: str | Path) -> Path:
        # Enforce relative-only paths
        p = Path(path)
        if p.is_absolute() or str(path).startswith("/"):
            raise ValueError(f"Absolute paths are rejected: {path}")
            
        # Normalize the path to remove redundant slashes, dot components, and resolved dot-dots.
        # Using normpath ensures consistent representation
        norm_str = os.path.normpath(str(path))
        norm_path = Path(norm_str)
        
        # If it resolves/normalizes to an absolute path, or starts with '..'
        if norm_path.is_absolute() or norm_str.startswith("..") or norm_path.parts and norm_path.parts[0] == "..":
            raise ValueError(f"Traversal or absolute paths are rejected: {path}")
            
        if self.base_dir is not None:
            # Compute resolved absolute path under the base directory
            resolved_absolute = (self.base_dir / norm_path).resolve()
            try:
                # Verify that it is strictly under the base directory
                resolved_absolute.relative_to(self.base_dir)
            except ValueError:
                raise ValueError(f"Traversal path escaped base directory: {path}")
            return resolved_absolute
            
        return norm_path
