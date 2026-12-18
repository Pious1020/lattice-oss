import hashlib
from pathlib import Path

class DedupStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, data: bytes, name: str) -> dict:
        sha256 = hashlib.sha256(data).hexdigest()
        target_path = self.root / sha256
        if target_path.exists():
            return {
                'sha256': sha256,
                'path': target_path,
                'name': name,
                'deduped': True
            }
        
        temp_path = self.root / f".tmp_{sha256}"
        try:
            temp_path.write_bytes(data)
            temp_path.replace(target_path)
        except Exception:
            if temp_path.exists():
                temp_path.unlink()
            raise
            
        return {
            'sha256': sha256,
            'path': target_path,
            'name': name,
            'deduped': False
        }

    def get(self, sha256: str) -> bytes:
        target_path = self.root / sha256
        if not target_path.exists():
            raise KeyError(f"sha256 {sha256} not found in store")
        return target_path.read_bytes()
