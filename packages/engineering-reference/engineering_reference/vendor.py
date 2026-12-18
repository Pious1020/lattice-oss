"""Verify vendored bytes against their pins and record provenance.

This module never fetches anything. It reads the bytes already checked into
``data/references``, verifies each against its :class:`SourcePin` sha256, and
writes ``PROVENANCE.json`` — a durable, reviewable record of exactly what was
vendored, from where, under what license basis, and when it was last
verified. If a vendored file goes missing or its bytes drift from the pin,
verification fails loudly instead of silently reading stale or tampered
bytes.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from .sources import PINS, SourcePin, data_dir


class MissingVendoredSourceError(FileNotFoundError):
    """A pinned source has no bytes on disk under data/references."""


class SourceIntegrityError(ValueError):
    """Vendored bytes no longer match their pinned sha256."""


@dataclass(frozen=True, slots=True)
class VendoredSource:
    pin: SourcePin
    content: bytes
    verified_sha256: str


def verify_source(pin: SourcePin, *, base_dir: Path | None = None) -> VendoredSource:
    """Read and hash-verify one pinned source; raise loudly on any mismatch."""

    root = base_dir if base_dir is not None else data_dir()
    path = pin.path(data_dir=root)
    if not path.is_file():
        raise MissingVendoredSourceError(
            f"vendored source {pin.source_id!r} is missing at {path}"
        )
    content = path.read_bytes()
    observed = hashlib.sha256(content).hexdigest()
    if observed != pin.expected_sha256:
        raise SourceIntegrityError(
            f"vendored source {pin.source_id!r} sha256 mismatch: "
            f"expected {pin.expected_sha256}, observed {observed}"
        )
    return VendoredSource(pin=pin, content=content, verified_sha256=observed)


def verify_all(*, base_dir: Path | None = None) -> tuple[VendoredSource, ...]:
    return tuple(verify_source(pin, base_dir=base_dir) for pin in PINS)


def write_provenance(*, base_dir: Path | None = None) -> Path:
    """Verify every pin and write PROVENANCE.json next to the vendored files."""

    root = base_dir if base_dir is not None else data_dir()
    verified = verify_all(base_dir=root)
    payload = {
        "verification_policy": "sha256 pins verified during deterministic corpus build",
        "sources": [
            {
                "source_id": item.pin.source_id,
                "title": item.pin.title,
                "source_designation": item.pin.source_designation,
                "publisher": item.pin.publisher,
                "vendored_file": item.pin.vendored_file,
                "sha256": item.verified_sha256,
                "page_locator": item.pin.page_locator,
                "upstream_url": item.pin.upstream_url,
                "retrieved_utc": item.pin.retrieved_utc,
                "license_basis": item.pin.license_basis,
                "license_note": item.pin.license_note,
            }
            for item in verified
        ],
    }
    out_path = root / "references" / "PROVENANCE.json"
    out_path.write_text(
        json.dumps(payload, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return out_path


__all__ = [
    "MissingVendoredSourceError",
    "SourceIntegrityError",
    "VendoredSource",
    "verify_all",
    "verify_source",
    "write_provenance",
]
