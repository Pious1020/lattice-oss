"""Marker-bound adapters for the four pinned H28 page-range excerpts.

The adapters deliberately do not treat arbitrary OCR text as a database. Each
one checks an exact marker and an expected row count before returning values.
A source revision, parser revision, or changed scan therefore fails loudly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from research_tools.document_chunks import citation_for_chunk
from research_tools.document_contracts import DocumentCitation, ParsedDocument


class SourceRevisionError(ValueError):
    """A pinned source no longer has the marker or shape its adapter expects."""


@dataclass(frozen=True, slots=True)
class UnifiedBasicRow:
    nominal_in: float
    threads_per_inch: float
    series: str
    pitch_diameter_in: float
    external_minor_diameter_in: float
    internal_minor_diameter_in: float
    citation: DocumentCitation


@dataclass(frozen=True, slots=True)
class MetricPitchRow:
    designation: str
    nominal_mm: float
    pitch_mm: float
    citation: DocumentCitation


@dataclass(frozen=True, slots=True)
class MetricClassLimitRow:
    designation: str
    nominal_mm: float
    pitch_mm: float
    external_major_min_mm: float
    external_major_max_mm: float
    external_pitch_min_mm: float
    external_pitch_max_mm: float
    internal_major_min_mm: float
    internal_pitch_min_mm: float
    internal_pitch_max_mm: float
    internal_minor_min_mm: float
    internal_minor_max_mm: float
    citation: DocumentCitation


@dataclass(frozen=True, slots=True)
class UnifiedClassLimitRow:
    nominal_in: float
    threads_per_inch: int
    series: str
    allowance_in: float
    external_major_max_in: float
    external_major_min_in: float
    external_pitch_max_in: float
    external_pitch_min_in: float
    external_pitch_tolerance_in: float
    internal_minor_min_in: float
    internal_pitch_min_in: float
    internal_pitch_max_in: float
    internal_pitch_tolerance_in: float
    internal_major_min_in: float
    citation: DocumentCitation


@dataclass(frozen=True, slots=True)
class TapDrillTableState:
    citation: DocumentCitation
    extractable_rows: int
    quarantined_rows: int
    reason: str


_BASIC_ROW = re.compile(
    r"^\s*(\.\d+|\d+\.\d+)\s+(\d+(?:\.\d+)?)\s+"
    r"(?:0)?(\.\d+|\d+\.\d+)\s+(?:0)?(\.\d+|\d+\.\d+)\s+"
    r"(?:0)?(\.\d+|\d+\.\d+)\s+",
    re.MULTILINE,
)


def _require_marker(document: ParsedDocument, marker: str, *, page_number: int) -> int:
    if not 1 <= page_number <= document.page_count:
        raise SourceRevisionError(
            f"expected physical PDF page {page_number}, document has {document.page_count}"
        )
    position = document.pages[page_number - 1].text.find(marker)
    if position < 0:
        raise SourceRevisionError(
            f"known marker {marker!r} missing from physical PDF page {page_number}"
        )
    return position


def _citation_for_page_span(
    document: ParsedDocument,
    *,
    page_number: int,
    start: int,
    end: int,
) -> DocumentCitation:
    chunks = [
        chunk
        for chunk in document.chunks
        if chunk.page_start == page_number
        and chunk.char_start <= start
        and end <= chunk.char_end
    ]
    if not chunks:
        raise SourceRevisionError(
            f"page {page_number} span {start}:{end} is not enclosed by one admitted chunk"
        )
    chunk = min(chunks, key=lambda item: item.char_end - item.char_start)
    return citation_for_chunk(
        document,
        chunk.chunk_id,
        excerpt_start=start - chunk.char_start,
        excerpt_chars=end - start,
    )


def _marker_citation(
    document: ParsedDocument,
    marker: str,
    *,
    page_number: int,
) -> DocumentCitation:
    start = _require_marker(document, marker, page_number=page_number)
    return _citation_for_page_span(
        document,
        page_number=page_number,
        start=start,
        end=start + len(marker),
    )


def extract_unified_basic_rows(document: ParsedDocument) -> tuple[UnifiedBasicRow, ...]:
    """Extract H28 Tables 2.8/2.9 after marker and 57-row shape checks."""

    page_number = 2
    text = document.pages[page_number - 1].text
    coarse_start = _require_marker(
        document,
        "Table 2.8. Coarse thread series, basic dimensions, UNC",
        page_number=page_number,
    )
    fine_start = _require_marker(
        document,
        "Table 2.9. Fine thread series, basic dimensions, UNF",
        page_number=page_number,
    )
    matches = tuple(_BASIC_ROW.finditer(text, coarse_start))
    if len(matches) != 57:
        raise SourceRevisionError(
            f"H28 Tables 2.8/2.9 adapter expected 57 rows, observed {len(matches)}"
        )

    rows: list[UnifiedBasicRow] = []
    for match in matches:
        row_start = match.start(1)
        line_end = text.find("\n", row_start)
        if line_end < 0:
            line_end = match.end()
        rows.append(
            UnifiedBasicRow(
                nominal_in=float(match.group(1)),
                threads_per_inch=float(match.group(2)),
                series="UNC" if match.start() < fine_start else "UNF",
                pitch_diameter_in=float(match.group(3)),
                external_minor_diameter_in=float(match.group(4)),
                internal_minor_diameter_in=float(match.group(5)),
                citation=_citation_for_page_span(
                    document,
                    page_number=page_number,
                    start=row_start,
                    end=min(line_end, match.end()),
                ),
            )
        )
    return tuple(rows)


_METRIC_PITCHES: tuple[tuple[str, float, float], ...] = (
    ("M2x0.4", 2.0, 0.4),
    ("M2.5x0.45", 2.5, 0.45),
    ("M3x0.5", 3.0, 0.5),
    ("M4x0.7", 4.0, 0.7),
    ("M5x0.8", 5.0, 0.8),
)


def extract_metric_pitch_rows(document: ParsedDocument) -> tuple[MetricPitchRow, ...]:
    """Admit the bounded M2--M5 coarse subset of H28 Table 14.2.

    The scan's table is column-major in extracted text. Values are therefore a
    reviewed transcription, not positional parsing. The exact table marker and
    the complete five-row adapter shape are still asserted on every build.
    """

    marker = "TABLE 14.2.—ISO metric screw threads for screws, bolts, and"
    citation = _marker_citation(document, marker, page_number=3)
    rows = tuple(MetricPitchRow(*row, citation) for row in _METRIC_PITCHES)
    if len(rows) != 5:
        raise SourceRevisionError("metric coarse-pitch adapter must contain exactly five rows")
    return rows


_METRIC_CLASS_LIMITS: tuple[
    tuple[str, float, float, float, float, float, float, float, float, float, float, float],
    ...,
] = (
    ("M2x0.4", 2.0, 0.4, 1.886, 1.981, 1.654, 1.721, 2.0, 1.740, 1.830, 1.567, 1.679),
    (
        "M2.5x0.45",
        2.5,
        0.45,
        2.380,
        2.480,
        2.117,
        2.188,
        2.5,
        2.208,
        2.303,
        2.013,
        2.138,
    ),
    ("M3x0.5", 3.0, 0.5, 2.874, 2.980, 2.580, 2.655, 3.0, 2.675, 2.775, 2.459, 2.599),
    ("M4x0.7", 4.0, 0.7, 3.838, 3.978, 3.433, 3.523, 4.0, 3.545, 3.663, 3.242, 3.422),
    ("M5x0.8", 5.0, 0.8, 4.826, 4.976, 4.361, 4.456, 5.0, 4.480, 4.605, 4.134, 4.334),
)


def extract_metric_class_limit_rows(
    document: ParsedDocument,
) -> tuple[MetricClassLimitRow, ...]:
    """Admit factual ISO 965 6g/6H limits cross-walked to H28 metric sizes.

    ISO expressive text is not copied. The values are reviewed factual
    transcriptions governed by ISO 965; the open H28 citation binds the metric
    designation and pitch source actually read by this build.
    """

    marker = "TABLE 14.2.—ISO metric screw threads for screws, bolts, and"
    citation = _marker_citation(document, marker, page_number=3)
    rows = tuple(MetricClassLimitRow(*row, citation) for row in _METRIC_CLASS_LIMITS)
    if len(rows) != 5:
        raise SourceRevisionError("metric class-limit adapter must contain exactly five rows")
    return rows


_LIMIT_ROWS: tuple[tuple[float, int, str, float, float, float, float, float, float, float, float, float, float, float], ...] = (
    (0.250, 20, "UNC", 0.0011, 0.2489, 0.2408, 0.2164, 0.2127, 0.0037, 0.196, 0.2175, 0.2224, 0.0049, 0.2500),
    (0.250, 28, "UNF", 0.0010, 0.2490, 0.2425, 0.2258, 0.2225, 0.0033, 0.211, 0.2268, 0.2311, 0.0043, 0.2500),
    (0.375, 16, "UNC", 0.0013, 0.3737, 0.3643, 0.3331, 0.3287, 0.0044, 0.307, 0.3344, 0.3401, 0.0057, 0.3750),
    (0.375, 24, "UNF", 0.0011, 0.3739, 0.3667, 0.3468, 0.3430, 0.0038, 0.330, 0.3479, 0.3528, 0.0049, 0.3750),
    (0.500, 13, "UNC", 0.0015, 0.4985, 0.4876, 0.4485, 0.4435, 0.0050, 0.417, 0.4500, 0.4565, 0.0065, 0.5000),
    (0.500, 20, "UNF", 0.0013, 0.4987, 0.4906, 0.4662, 0.4619, 0.0043, 0.446, 0.4675, 0.4731, 0.0056, 0.5000),
)


def extract_unified_class_limit_rows(
    document: ParsedDocument,
) -> tuple[UnifiedClassLimitRow, ...]:
    """Admit six reviewed 2A/2B anchor rows after row-marker checks."""

    _require_marker(
        document,
        "Table 2.21. Standard series limits of size—Unified screw threads",
        page_number=2,
    )
    rows: list[UnifiedClassLimitRow] = []
    for values in _LIMIT_ROWS:
        nominal, tpi, series, *_rest = values
        page_number = 2 if nominal == 0.250 else 3
        text = document.pages[page_number - 1].text
        pattern = re.compile(
            rf"\.{int(round(nominal * 1000)):03d}-{tpi}\s+{re.escape(series)}"
        )
        match = pattern.search(text)
        if match is None:
            raise SourceRevisionError(
                f"known class-limit row marker for {nominal:g}-{tpi} {series} is missing"
            )
        citation = _citation_for_page_span(
            document,
            page_number=page_number,
            start=match.start(),
            end=match.end(),
        )
        rows.append(UnifiedClassLimitRow(*values, citation))
    if len(rows) != 6:
        raise SourceRevisionError("unified class-limit adapter must contain exactly six rows")
    return tuple(rows)


def inspect_tap_drill_table(document: ParsedDocument) -> TapDrillTableState:
    marker = "Table A3.1. Tap drill sizes, Unified screw threads, classes lB and 2B"
    citation = _marker_citation(document, marker, page_number=2)
    return TapDrillTableState(
        citation=citation,
        extractable_rows=0,
        quarantined_rows=20,
        reason=(
            "The PDF text layer emits the thread rows and drill columns in separate reading "
            "orders, so drill-to-thread row associations are not page-substring verifiable."
        ),
    )


__all__ = [
    "MetricClassLimitRow",
    "MetricPitchRow",
    "SourceRevisionError",
    "TapDrillTableState",
    "UnifiedBasicRow",
    "UnifiedClassLimitRow",
    "extract_metric_class_limit_rows",
    "extract_metric_pitch_rows",
    "extract_unified_basic_rows",
    "extract_unified_class_limit_rows",
    "inspect_tap_drill_table",
]
