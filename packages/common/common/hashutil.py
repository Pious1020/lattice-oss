"""Hashing utility functions."""

from __future__ import annotations

import hashlib
from pathlib import Path


def sha256_file(path: str | Path, prefix_len: int | None = 16) -> str:
    """Calculate the SHA-256 hash of a file.

    Returns the first `prefix_len` characters of the hex digest,
    or the full digest if `prefix_len` is None.
    """
    path = Path(path)
    hasher = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    hexdigest = hasher.hexdigest()
    if prefix_len is not None:
        return hexdigest[:prefix_len]
    return hexdigest
