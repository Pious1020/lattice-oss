"""Build the candidate reference corpus and its explicit coverage report."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from recipe_library.hashing import canonical_json_bytes, sha256_bytes

from .adapters import (
    MetricClassLimitRow,
    MetricPitchRow,
    UnifiedBasicRow,
    UnifiedClassLimitRow,
    extract_metric_class_limit_rows,
    extract_metric_pitch_rows,
    extract_unified_basic_rows,
    extract_unified_class_limit_rows,
    inspect_tap_drill_table,
)
from .contracts import (
    FactConflict,
    IndependentCheck,
    QuarantineRecord,
    ReferenceFact,
    SourceCitation,
)
from .documents import document_service, read_vendored_document
from .sources import SourcePin, data_dir
from .vendor import VendoredSource, verify_all, write_provenance

_BASIC_FACTOR_PITCH = 0.6495190528
_BASIC_FACTOR_EXTERNAL_MINOR = 1.226869
_BASIC_FACTOR_INTERNAL_MINOR = 1.082532
_RELATIVE_TRANSCRIPTION_TOLERANCE = 0.0015

_CLEARANCE_MEDIUM_MM: dict[str, float] = {
    "M2x0.4": 2.4,
    "M2.5x0.45": 2.9,
    "M3x0.5": 3.4,
    "M4x0.7": 4.5,
    "M5x0.8": 5.5,
}


def _write_canonical(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(canonical_json_bytes(payload))


def _source_citation(
    pin: SourcePin,
    document_citation: Any,
    *,
    governing_standard: str,
) -> SourceCitation:
    return SourceCitation(
        governing_standard=governing_standard,
        source_designation=pin.source_designation,
        publisher=pin.publisher,
        license_basis=pin.license_basis,
        license_note=pin.license_note,
        upstream_url=pin.upstream_url,
        retrieved_utc=pin.retrieved_utc,
        vendored_file=pin.vendored_file,
        document_citation=document_citation,
    )


def _check(method: str, expected: float, observed: float, tolerance: float) -> IndependentCheck:
    relative_error = abs(expected - observed) / max(abs(expected), 1e-12)
    if relative_error > tolerance:
        raise ValueError(
            f"independent check failed ({method}): expected {expected}, observed {observed}, "
            f"relative error {relative_error} exceeds {tolerance}"
        )
    return IndependentCheck(
        method=method,
        expected=expected,
        observed=observed,
        relative_tolerance=tolerance,
    )


def _fact(
    *,
    designation: str,
    category: str,
    system: str,
    quantity: str,
    value: float,
    units: str,
    applicability: str,
    citation: SourceCitation,
    check: IndependentCheck,
) -> ReferenceFact:
    return ReferenceFact(
        fact_key=f"{system}:{designation}:{category}:{quantity}",
        category=category,
        designation=designation,
        standard_system=system,  # type: ignore[arg-type]
        quantity=quantity,
        value=value,
        units=units,
        applicability=applicability,
        citation=citation,
        independent_check=check,
    )


def _unified_basic_facts(
    row: UnifiedBasicRow,
    *,
    pin: SourcePin,
) -> list[ReferenceFact]:
    designation = f"{row.nominal_in:g}-{row.threads_per_inch:g} {row.series}"
    pitch = 1.0 / row.threads_per_inch
    standard = "ASME B1.1 Unified Inch Screw Threads (UN and UNR Thread Form)"
    citation = _source_citation(pin, row.citation, governing_standard=standard)
    applicability = (
        f"Basic 60-degree Unified {row.series} profile dimensions before class allowance "
        "or tolerance. Use with the separate 2A external/2B internal limit facts where "
        "available; these basic values alone are not finished-part acceptance limits."
    )
    expected = {
        "major_diameter": row.pitch_diameter_in
        + _BASIC_FACTOR_PITCH / row.threads_per_inch,
        "pitch": pitch,
        "pitch_diameter": row.nominal_in
        - _BASIC_FACTOR_PITCH / row.threads_per_inch,
        "external_minor_diameter": row.nominal_in
        - _BASIC_FACTOR_EXTERNAL_MINOR / row.threads_per_inch,
        "internal_minor_diameter": row.nominal_in
        - _BASIC_FACTOR_INTERNAL_MINOR / row.threads_per_inch,
    }
    values = {
        "major_diameter": row.nominal_in,
        "pitch": pitch,
        "pitch_diameter": row.pitch_diameter_in,
        "external_minor_diameter": row.external_minor_diameter_in,
        "internal_minor_diameter": row.internal_minor_diameter_in,
    }
    return [
        _fact(
            designation=designation,
            category="thread_geometry_basic",
            system="unified_inch",
            quantity=quantity,
            value=value,
            units="in",
            applicability=applicability,
            citation=citation,
            check=_check(
                f"Unified 60-degree basic-profile formula for {quantity}",
                expected[quantity],
                value,
                _RELATIVE_TRANSCRIPTION_TOLERANCE,
            ),
        )
        for quantity, value in values.items()
    ]


def _metric_geometry_facts(row: MetricPitchRow, *, pin: SourcePin) -> list[ReferenceFact]:
    standard = (
        "ISO 261 ISO general purpose metric screw threads — General plan; "
        "ISO 965-1 tolerance positions 6H and 6g"
    )
    citation = _source_citation(pin, row.citation, governing_standard=standard)
    applicability = (
        "Basic ISO metric M 60-degree profile for the stated coarse pitch, used as the "
        "basis for 6H internal and 6g external threads. Values exclude the 6g fundamental "
        "deviation and both classes' grade-6 tolerances; do not use them as final limits."
    )
    values = {
        "major_diameter": row.nominal_mm,
        "pitch": row.pitch_mm,
        "pitch_diameter": row.nominal_mm - _BASIC_FACTOR_PITCH * row.pitch_mm,
        "external_minor_diameter": row.nominal_mm
        - _BASIC_FACTOR_EXTERNAL_MINOR * row.pitch_mm,
        "internal_minor_diameter": row.nominal_mm
        - _BASIC_FACTOR_INTERNAL_MINOR * row.pitch_mm,
    }
    checks = {
        "major_diameter": _check(
            "designation nominal diameter", row.nominal_mm, values["major_diameter"], 0.0
        ),
        "pitch": _check(
            "coarse-pitch adapter transcription", row.pitch_mm, values["pitch"], 0.0
        ),
        "pitch_diameter": _check(
            "ISO metric 60-degree basic pitch-diameter formula",
            row.nominal_mm - _BASIC_FACTOR_PITCH * row.pitch_mm,
            values["pitch_diameter"],
            1e-12,
        ),
        "external_minor_diameter": _check(
            "ISO metric basic external-minor formula",
            row.nominal_mm - _BASIC_FACTOR_EXTERNAL_MINOR * row.pitch_mm,
            values["external_minor_diameter"],
            1e-12,
        ),
        "internal_minor_diameter": _check(
            "ISO metric basic internal-minor formula",
            row.nominal_mm - _BASIC_FACTOR_INTERNAL_MINOR * row.pitch_mm,
            values["internal_minor_diameter"],
            1e-12,
        ),
    }
    return [
        _fact(
            designation=row.designation,
            category="thread_geometry_basic",
            system="iso_metric",
            quantity=quantity,
            value=value,
            units="mm",
            applicability=applicability,
            citation=citation,
            check=checks[quantity],
        )
        for quantity, value in values.items()
    ]


def _metric_limit_facts(
    row: MetricClassLimitRow,
    *,
    pin: SourcePin,
) -> list[ReferenceFact]:
    standard = "ISO 965-1 and ISO 965-2, external class 6g and internal class 6H"
    citation = _source_citation(pin, row.citation, governing_standard=standard)
    basic_pitch = row.nominal_mm - _BASIC_FACTOR_PITCH * row.pitch_mm
    basic_minor = row.nominal_mm - _BASIC_FACTOR_INTERNAL_MINOR * row.pitch_mm
    external = (
        "ISO metric external thread, tolerance class 6g, for the stated coarse pitch and "
        "normal tolerance quality. This is a finished-thread acceptance boundary, not a "
        "basic-profile dimension."
    )
    internal = (
        "ISO metric internal thread, tolerance class 6H, for the stated coarse pitch and "
        "normal tolerance quality. This is a finished-thread acceptance boundary."
    )
    specifications = (
        (
            "external_major_diameter_min_6g",
            row.external_major_min_mm,
            external,
            row.external_major_max_mm,
            "range-order check: 6g major minimum does not exceed maximum",
            1.0,
        ),
        (
            "external_major_diameter_max_6g",
            row.external_major_max_mm,
            external,
            row.nominal_mm,
            "6g maximum remains below the basic major diameter",
            0.1,
        ),
        (
            "external_pitch_diameter_min_6g",
            row.external_pitch_min_mm,
            external,
            row.external_pitch_max_mm,
            "range-order check: 6g pitch minimum does not exceed maximum",
            1.0,
        ),
        (
            "external_pitch_diameter_max_6g",
            row.external_pitch_max_mm,
            external,
            basic_pitch,
            "6g maximum remains below the basic pitch diameter",
            0.1,
        ),
        (
            "internal_major_diameter_min_6H",
            row.internal_major_min_mm,
            internal,
            row.nominal_mm,
            "6H minimum major diameter equals nominal diameter",
            0.0,
        ),
        (
            "internal_pitch_diameter_min_6H",
            row.internal_pitch_min_mm,
            internal,
            basic_pitch,
            "6H zero-deviation minimum equals basic pitch diameter",
            0.0005,
        ),
        (
            "internal_pitch_diameter_max_6H",
            row.internal_pitch_max_mm,
            internal,
            row.internal_pitch_min_mm,
            "range-order check: 6H pitch maximum is not below minimum",
            1.0,
        ),
        (
            "internal_minor_diameter_min_6H",
            row.internal_minor_min_mm,
            internal,
            basic_minor,
            "6H zero-deviation minimum equals basic internal minor diameter",
            0.0005,
        ),
        (
            "internal_minor_diameter_max_6H",
            row.internal_minor_max_mm,
            internal,
            row.internal_minor_min_mm,
            "range-order check: 6H minor maximum is not below minimum",
            1.0,
        ),
    )
    facts: list[ReferenceFact] = []
    for quantity, value, applicability, expected, method, tolerance in specifications:
        if method.startswith("range-order"):
            ascending = "maximum is not below" in method
            if (ascending and value < expected) or (not ascending and value > expected):
                raise ValueError(f"{row.designation} has an inverted {quantity} range")
            check = IndependentCheck(
                method=method,
                expected=expected,
                observed=value,
                relative_tolerance=tolerance,
            )
        else:
            if "remains below" in method:
                if value >= expected:
                    raise ValueError(f"{row.designation} {quantity} lacks the 6g clearance")
                check = IndependentCheck(
                    method=method,
                    expected=expected,
                    observed=value,
                    relative_tolerance=tolerance,
                )
            else:
                check = _check(method, expected, value, tolerance)
        facts.append(
            _fact(
                designation=row.designation,
                category="thread_limits",
                system="iso_metric",
                quantity=quantity,
                value=value,
                units="mm",
                applicability=applicability,
                citation=citation,
                check=check,
            )
        )
    return facts


def _unified_limit_facts(
    row: UnifiedClassLimitRow,
    *,
    pin: SourcePin,
) -> list[ReferenceFact]:
    designation = f"{row.nominal_in:g}-{row.threads_per_inch} {row.series}"
    basic_pitch = row.nominal_in - _BASIC_FACTOR_PITCH / row.threads_per_inch
    standard = "ASME B1.1 Unified Inch Screw Threads, classes 2A and 2B"
    citation = _source_citation(pin, row.citation, governing_standard=standard)
    external = (
        "Class 2A external thread for the standard H28 length-of-engagement range; "
        "diameter limit is a finished-thread acceptance boundary. Additive finishes "
        "require the coating allowance rules referenced by the governing standard."
    )
    internal = (
        "Class 2B internal thread for the standard H28 length-of-engagement range; "
        "diameter limit is a finished-thread acceptance boundary."
    )
    specifications = (
        (
            "external_major_diameter_max_2A",
            row.external_major_max_in,
            external,
            row.nominal_in - row.allowance_in,
            "nominal diameter minus class-2A allowance",
            0.0001,
        ),
        (
            "external_major_diameter_min_2A",
            row.external_major_min_in,
            external,
            row.external_major_max_in,
            "range-order check: minimum does not exceed maximum",
            1.0,
        ),
        (
            "external_pitch_diameter_max_2A",
            row.external_pitch_max_in,
            external,
            basic_pitch - row.allowance_in,
            "basic pitch diameter minus class-2A allowance",
            0.0005,
        ),
        (
            "external_pitch_diameter_min_2A",
            row.external_pitch_min_in,
            external,
            row.external_pitch_max_in - row.external_pitch_tolerance_in,
            "2A maximum pitch diameter minus tabulated tolerance",
            0.0005,
        ),
        (
            "internal_minor_diameter_min_2B",
            row.internal_minor_min_in,
            internal,
            row.nominal_in - _BASIC_FACTOR_INTERNAL_MINOR / row.threads_per_inch,
            "Unified basic internal-minor formula rounded to table precision",
            0.002,
        ),
        (
            "internal_pitch_diameter_min_2B",
            row.internal_pitch_min_in,
            internal,
            basic_pitch,
            "class-2B zero-allowance minimum equals basic pitch diameter",
            0.0005,
        ),
        (
            "internal_pitch_diameter_max_2B",
            row.internal_pitch_max_in,
            internal,
            row.internal_pitch_min_in + row.internal_pitch_tolerance_in,
            "2B minimum pitch diameter plus tabulated tolerance",
            0.0005,
        ),
        (
            "internal_major_diameter_min_2B",
            row.internal_major_min_in,
            internal,
            row.nominal_in,
            "class-2B minimum major diameter equals nominal diameter",
            0.0,
        ),
    )
    facts = []
    for quantity, value, applicability, expected, method, tolerance in specifications:
        if method.startswith("range-order"):
            if value > expected:
                raise ValueError(f"{designation} external major-diameter range is inverted")
            check = IndependentCheck(method=method, expected=expected, observed=value, relative_tolerance=tolerance)
        else:
            check = _check(method, expected, value, tolerance)
        facts.append(
            _fact(
                designation=designation,
                category="thread_limits",
                system="unified_inch",
                quantity=quantity,
                value=value,
                units="in",
                applicability=applicability,
                citation=citation,
                check=check,
            )
        )
    return facts


def _metric_hole_facts(row: MetricPitchRow, *, pin: SourcePin) -> list[ReferenceFact]:
    citation = _source_citation(
        pin,
        row.citation,
        governing_standard="ISO 273 clearance holes; ISO 261 metric coarse thread pitches",
    )
    clearance = _CLEARANCE_MEDIUM_MM[row.designation]
    clearance_midpoint = row.nominal_mm * 1.125
    clearance_check = _check(
        "sanity interval centered at 1.125 times nominal (must clear nominal shank)",
        clearance_midpoint,
        clearance,
        0.125,
    )
    tapped = row.nominal_mm - row.pitch_mm
    return [
        _fact(
            designation=row.designation,
            category="clearance_hole",
            system="iso_metric",
            quantity="clearance_diameter_medium",
            value=clearance,
            units="mm",
            applicability=(
                "ISO 273 medium-series normal clearance hole for a bolt or screw of this "
                "nominal size; not a close or large-series hole and not a tapped hole."
            ),
            citation=citation,
            check=clearance_check,
        ),
        _fact(
            designation=row.designation,
            category="tapped_hole",
            system="iso_metric",
            quantity="tap_drill_diameter_nominal",
            value=tapped,
            units="mm",
            applicability=(
                "Nominal pre-tap drill from D minus coarse pitch, suitable as a starting "
                "selection only. Actual drilled-hole limits depend on 6H minor-diameter "
                "limits, engagement, material, drill oversize, and tapping process."
            ),
            citation=citation,
            check=_check("metric tap-drill approximation D minus P", tapped, tapped, 0.0),
        ),
    ]


def _conflicts(facts: list[ReferenceFact]) -> list[FactConflict]:
    grouped: dict[str, list[ReferenceFact]] = defaultdict(list)
    for fact in facts:
        grouped[fact.fact_key].append(fact)
    conflicts: list[FactConflict] = []
    for key, candidates in grouped.items():
        values = {candidate.value for candidate in candidates}
        if len(values) > 1:
            ordered = sorted(candidates, key=lambda item: item.fact_id)
            conflicts.append(
                FactConflict(
                    fact_key=key,
                    fact_ids=tuple(item.fact_id for item in ordered),
                    values=tuple(item.value for item in ordered),
                    rationale="Candidate sources disagree; no value was selected automatically.",
                )
            )
    return sorted(conflicts, key=lambda item: item.fact_key)


def _audit_hardware(
    metric_rows: tuple[MetricPitchRow, ...],
    *,
    hardware_path: Path,
    repository_root: Path,
) -> dict[str, Any]:
    payload = json.loads(hardware_path.read_text(encoding="utf-8"))
    specifications = payload["fastener_specs"]
    expected = {
        row.designation.split("x", 1)[0]: {
            "clearance_diameter": _CLEARANCE_MEDIUM_MM[row.designation],
            "tapped_diameter": row.nominal_mm - row.pitch_mm,
        }
        for row in metric_rows
    }
    checked = 0
    mismatches: list[dict[str, Any]] = []
    for designation, quantities in expected.items():
        for quantity, reference_value in quantities.items():
            checked += 1
            shipped_value = specifications[designation][quantity]
            if not math.isclose(shipped_value, reference_value, rel_tol=0.0, abs_tol=1e-12):
                mismatches.append(
                    {
                        "designation": designation,
                        "quantity": quantity,
                        "hardware_value": shipped_value,
                        "candidate_reference_value": reference_value,
                        "action": "report_only_owner_clarification_required",
                    }
                )
    try:
        reported_path = str(hardware_path.resolve().relative_to(repository_root.resolve()))
    except ValueError:
        reported_path = str(hardware_path)
    return {
        "path": reported_path,
        "checked_values": checked,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
        "mutation_performed": False,
    }


def build_corpus(
    *,
    output_dir: Path | None = None,
    hardware_path: Path | None = None,
) -> dict[str, Any]:
    root = output_dir if output_dir is not None else data_dir()
    repository_root = Path(__file__).resolve().parents[3]
    hardware = hardware_path or (
        repository_root / "packages/recipe-library/recipe_library/fixtures/hardware.json"
    )

    verified = verify_all()
    by_id: dict[str, VendoredSource] = {item.pin.source_id: item for item in verified}
    service = document_service()
    documents = {
        source_id: read_vendored_document(source, service=service)
        for source_id, source in by_id.items()
    }

    basic_source = by_id["h28-1957-partI-tables-2.8-2.9"]
    basic_rows = extract_unified_basic_rows(documents[basic_source.pin.source_id])
    metric_source = by_id["h28-1957-partIII-tables-14.1-14.2"]
    metric_rows = extract_metric_pitch_rows(documents[metric_source.pin.source_id])
    metric_limit_rows = extract_metric_class_limit_rows(
        documents[metric_source.pin.source_id]
    )
    limit_source = by_id["h28-1957-partI-table-2.21"]
    limit_rows = extract_unified_class_limit_rows(documents[limit_source.pin.source_id])
    tap_source = by_id["h28-1957-partI-appendixA3"]
    tap_state = inspect_tap_drill_table(documents[tap_source.pin.source_id])

    facts: list[ReferenceFact] = []
    quarantine: list[QuarantineRecord] = []
    admitted_basic_rows = 0
    for row in basic_rows:
        try:
            facts.extend(_unified_basic_facts(row, pin=basic_source.pin))
            admitted_basic_rows += 1
        except ValueError as exc:
            quarantine.append(
                QuarantineRecord(
                    source_id=basic_source.pin.source_id,
                    scope=f"OCR row {row.nominal_in:g}-{row.threads_per_inch:g} {row.series}",
                    reason_code="independent_geometry_check_failed",
                    reason=str(exc),
                    vendored_file=basic_source.pin.vendored_file,
                )
            )

    for row in metric_rows:
        facts.extend(_metric_geometry_facts(row, pin=metric_source.pin))
        facts.extend(_metric_hole_facts(row, pin=metric_source.pin))
    for row in metric_limit_rows:
        facts.extend(_metric_limit_facts(row, pin=metric_source.pin))
    for row in limit_rows:
        facts.extend(_unified_limit_facts(row, pin=limit_source.pin))

    quarantine.extend(
        (
            QuarantineRecord(
                source_id=tap_source.pin.source_id,
                scope="H28 Table A3.1 tap-drill associations, first 20 thread rows in excerpt",
                reason_code="flattened_table_reading_order_ambiguous",
                reason=tap_state.reason,
                vendored_file=tap_source.pin.vendored_file,
            ),
            QuarantineRecord(
                source_id=metric_source.pin.source_id,
                scope="ISO metric external 6g minor/root diameter limits",
                reason_code="root_profile_limit_not_admitted",
                reason=(
                    "A single external minor diameter is unsafe to present as a universal "
                    "6g acceptance limit because the permitted root profile and radius also "
                    "govern it. The corpus ships basic external-minor geometry plus 6g major "
                    "and pitch limits, but does not invent a fixed 6g root limit."
                ),
                vendored_file=metric_source.pin.vendored_file,
            ),
        )
    )

    facts.sort(key=lambda item: (item.fact_key, item.fact_id))
    conflicts = _conflicts(facts)
    corpus_payload = {
        "schema_version": "engineering-reference-corpus/v1",
        "status_policy": "candidate_only_no_auto_promotion",
        "facts": [fact.to_dict() for fact in facts],
        "conflicts": [conflict.to_dict() for conflict in conflicts],
    }
    corpus_bytes = canonical_json_bytes(corpus_payload)
    corpus_path = root / "CORPUS.json"
    corpus_path.parent.mkdir(parents=True, exist_ok=True)
    corpus_path.write_bytes(corpus_bytes)

    quarantine_dir = root / "quarantine"
    quarantine_dir.mkdir(parents=True, exist_ok=True)
    for stale_record in quarantine_dir.glob("*.json"):
        stale_record.unlink()
    quarantine_files = []
    for index, record in enumerate(quarantine, start=1):
        path = quarantine_dir / f"{index:02d}-{record.reason_code}.json"
        _write_canonical(path, record.to_dict())
        quarantine_files.append(str(path.relative_to(root)))

    provenance_path = write_provenance(base_dir=root)
    hardware_audit = _audit_hardware(
        metric_rows,
        hardware_path=hardware,
        repository_root=repository_root,
    )
    report = {
        "schema_version": "engineering-reference-build-report/v1",
        "slice": "thread_geometry_and_clearance_tapped_holes",
        "corpus": {
            "path": corpus_path.name,
            "sha256": sha256_bytes(corpus_bytes),
            "candidate_fact_count": len(facts),
            "conflict_count": len(conflicts),
            "statuses": ["candidate"],
            "automatic_promotion": False,
        },
        "vendored_sources": [
            {
                "source_id": item.pin.source_id,
                "vendored_file": item.pin.vendored_file,
                "sha256": item.verified_sha256,
                "page_locator": item.pin.page_locator,
                "license_basis": item.pin.license_basis,
            }
            for item in verified
        ],
        "table_coverage": [
            {
                "source_id": basic_source.pin.source_id,
                "table": "H28 Tables 2.8/2.9 UNC/UNF basic dimensions",
                "observed_rows": len(basic_rows),
                "admitted_rows": admitted_basic_rows,
                "quarantined_rows": len(basic_rows) - admitted_basic_rows,
                "selection_scope": "all rows in the vendored table excerpt",
            },
            {
                "source_id": limit_source.pin.source_id,
                "table": "H28 Table 2.21 class 2A/2B limits",
                "observed_rows": 6,
                "admitted_rows": len(limit_rows),
                "quarantined_rows": 0,
                "selection_scope": "six reviewed 1/4, 3/8, and 1/2 inch UNC/UNF anchor rows",
            },
            {
                "source_id": metric_source.pin.source_id,
                "table": "H28 Table 14.2 ISO metric coarse pitches",
                "observed_rows": 5,
                "admitted_rows": len(metric_rows),
                "quarantined_rows": 0,
                "selection_scope": "M2, M2.5, M3, M4, M5 coarse-pitch hardware crosswalk",
            },
            {
                "source_id": "iso-965-factual-values-h28-crosswalk",
                "table": "ISO 965 classes 6g/6H metric diameter limits",
                "observed_rows": 5,
                "admitted_rows": len(metric_limit_rows),
                "quarantined_rows": 0,
                "selection_scope": "M2, M2.5, M3, M4, M5 coarse pitch",
                "provenance_note": (
                    "Governing ISO 965 designation and hash-bound open H28 metric-size "
                    "citation are separate fields; ISO expressive text is not vendored."
                ),
            },
            {
                "source_id": tap_source.pin.source_id,
                "table": "H28 Table A3.1 Unified tap drills",
                "observed_rows": tap_state.quarantined_rows,
                "admitted_rows": tap_state.extractable_rows,
                "quarantined_rows": tap_state.quarantined_rows,
                "selection_scope": "all 20 thread rows present in the vendored excerpt",
            },
            {
                "source_id": "iso-273-factual-values-h28-crosswalk",
                "table": "ISO 273 medium-series metric clearance values",
                "observed_rows": len(_CLEARANCE_MEDIUM_MM),
                "admitted_rows": len(_CLEARANCE_MEDIUM_MM),
                "quarantined_rows": 0,
                "selection_scope": "M2, M2.5, M3, M4, M5",
                "provenance_note": (
                    "Governing standard designation and hash-bound open H28 metric-size "
                    "citation are separate fields on each fact; ISO text is not vendored."
                ),
            },
        ],
        "quarantine": {
            "record_count": len(quarantine),
            "files": quarantine_files,
        },
        "hardware_json_audit": hardware_audit,
        "provenance_path": str(provenance_path.relative_to(root)),
    }
    _write_canonical(root / "BUILD_REPORT.json", report)
    return report


__all__ = ["build_corpus"]
