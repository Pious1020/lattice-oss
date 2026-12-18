"""Pinned vendor sources for the open engineering reference corpus.

This module is a pin table only: it names the vendored files this package
ships under ``data/references`` and the sha256 they must hash to. It
deliberately contains no downloader. Getting new bytes into
``data/references`` is a human/agent research act done once, out of band;
:mod:`engineering_reference.vendor` only ever verifies what is already on
disk against these pins.

Every source here is a US government work (National Bureau of Standards
Handbook H28, 1957). NBS/NIST publications are not Standard Reference Data
(the SRD Act carve-out NIST can hold copyright on); as ordinary US
government works they are public domain and safe to vendor page ranges of
directly, unlike ISO/ASME standard text or NIST SRD.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

_LICENSE_BASIS = "us_government_work_public_domain"
_LICENSE_NOTE = (
    "National Bureau of Standards Handbook, a US government work under 17 U.S.C. 105; "
    "not Standard Reference Data under the SRD Act, and therefore not NIST-copyrightable."
)
_PUBLISHER = "National Bureau of Standards (predecessor to NIST)"


@dataclass(frozen=True, slots=True)
class SourcePin:
    """One vendored page-range extract, pinned by content hash."""

    source_id: str
    title: str
    source_designation: str
    publisher: str
    vendored_file: str
    expected_sha256: str
    page_locator: str
    upstream_url: str
    retrieved_utc: str
    license_basis: str
    license_note: str

    def path(self, *, data_dir: Path) -> Path:
        return data_dir / "references" / self.vendored_file


def data_dir() -> Path:
    return Path(__file__).resolve().parent / "data"


PINS: tuple[SourcePin, ...] = (
    SourcePin(
        source_id="h28-1957-partI-tables-2.8-2.9",
        title="Screw-Thread Standards for Federal Services, 1957. Handbook H28 (1957), Part I",
        source_designation="NBS Handbook H28 (1957), Part I, Tables 2.8 and 2.9",
        publisher=_PUBLISHER,
        vendored_file="H28-1957-PartI-table2.8-2.9-basic-dimensions.pdf",
        expected_sha256="fedabc4380ca7808d820d72250e069d133345047cbe3b0d1c9d7a67829639409",
        page_locator="PDF pages 42-43 of the Part I volume; Table 2.8 (UNC) and Table 2.9 (UNF)",
        upstream_url="https://archive.org/download/screwthreadstand2811unit/screwthreadstand2811unit.pdf",
        retrieved_utc="2026-07-28",
        license_basis=_LICENSE_BASIS,
        license_note=_LICENSE_NOTE,
    ),
    SourcePin(
        source_id="h28-1957-partI-table-2.21",
        title="Screw-Thread Standards for Federal Services, 1957. Handbook H28 (1957), Part I",
        source_designation="NBS Handbook H28 (1957), Part I, Table 2.21",
        publisher=_PUBLISHER,
        vendored_file="H28-1957-PartI-table2.21-limits-of-size-excerpt.pdf",
        expected_sha256="10bdc43ef971c2f6f237753c9a15d867c995827c4af3b2aed953e9ccc36290c1",
        page_locator="PDF pages 59-61 of the Part I volume; Table 2.21, classes 1A/2A/3A/1B/2B/3B",
        upstream_url="https://archive.org/download/screwthreadstand2811unit/screwthreadstand2811unit.pdf",
        retrieved_utc="2026-07-28",
        license_basis=_LICENSE_BASIS,
        license_note=_LICENSE_NOTE,
    ),
    SourcePin(
        source_id="h28-1957-partI-appendixA3",
        title="Screw-Thread Standards for Federal Services, 1957. Handbook H28 (1957), Part I",
        source_designation="NBS Handbook H28 (1957), Part I, Appendix A3",
        publisher=_PUBLISHER,
        vendored_file="H28-1957-PartI-appendixA3-tap-drill-sizes-excerpt.pdf",
        expected_sha256="d7acddeab0171f9cf4e858f7719876c566b7eb642e9fb40568bc261f169ea693",
        page_locator="PDF pages 221-222 of the Part I volume; Appendix A3, Table A3.1",
        upstream_url="https://archive.org/download/screwthreadstand2811unit/screwthreadstand2811unit.pdf",
        retrieved_utc="2026-07-28",
        license_basis=_LICENSE_BASIS,
        license_note=_LICENSE_NOTE,
    ),
    SourcePin(
        source_id="h28-1957-partIII-tables-14.1-14.2",
        title=(
            "Screw-Thread Standards for Federal Services, 1957. Handbook H28 (1957), "
            "Part III"
        ),
        source_designation="NBS Handbook H28 (1957), Part III, Tables 14.1 and 14.2",
        publisher=_PUBLISHER,
        vendored_file="H28-1957-PartIII-tables14.1-14.2-iso-metric-excerpt.pdf",
        expected_sha256="25531f1c1caf857e077d2e883cd9c40ef2ebfaeade88871346fb2c4b36a01b89",
        page_locator="PDF pages 70-72 of the Part III volume; Tables 14.1 and 14.2, ISO metric threads",
        upstream_url="https://archive.org/download/DTIC_ADA279121/DTIC_ADA279121.pdf",
        retrieved_utc="2026-07-28",
        license_basis=_LICENSE_BASIS,
        license_note=_LICENSE_NOTE,
    ),
)


def pin_by_id(source_id: str) -> SourcePin:
    for pin in PINS:
        if pin.source_id == source_id:
            return pin
    raise KeyError(f"unknown source_id {source_id!r}")


__all__ = ["PINS", "SourcePin", "data_dir", "pin_by_id"]
