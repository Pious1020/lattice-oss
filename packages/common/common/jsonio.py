"""Deterministic JSON I/O: same data -> same bytes (state hashing, replayability)."""

from __future__ import annotations

import json
import math
import zipfile
from pathlib import Path
from pathlib import PurePosixPath
from typing import Any

from .errors import PackagingError


def _canon(value: Any) -> Any:
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"non-finite float in state: {value}")
        # normalize -0.0 and float noise at nanometer scale (state units are mm)
        r = round(value, 9)
        return 0.0 if r == 0 else r
    if isinstance(value, dict):
        return {k: _canon(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canon(v) for v in value]
    return value


def dumps(data: Any, indent: int | None = 2) -> str:
    return json.dumps(_canon(data), sort_keys=True, indent=indent, ensure_ascii=False)


def dump_file(path: str | Path, data: Any) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(data) + "\n")
    return path


def load_file(path: str | Path) -> Any:
    return json.loads(Path(path).read_text())


def _safe_zip_member(name: str) -> bool:
    if not name or "\\" in name or name.startswith("/"):
        return False
    path = PurePosixPath(name)
    if path.is_absolute():
        return False
    parts = path.parts
    if any(part in ("..", ".", "") for part in parts):
        return False
    if any(":" in part for part in parts):
        return False
    return True


def safe_zip_members(path: str | Path) -> list[str]:
    """Return archive member names after rejecting traversal and unsafe paths."""

    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()

    # Check for duplicates
    seen = set()
    duplicates = []
    for name in names:
        if name in seen:
            if name not in duplicates:
                duplicates.append(name)
        seen.add(name)
    if duplicates:
        raise PackagingError(f"duplicate zip members: {duplicates}")

    unsafe = [name for name in names if not _safe_zip_member(name)]
    if unsafe:
        raise PackagingError(f"unsafe zip members: {unsafe}")
    return names
