from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from bom import (
    FASTENER_STANDARDS,
    HEADS,
    THREADS,
    AmbiguousDesignationError,
    DoubleNormalizationError,
    JointStack,
    SelectionStatus,
    StandardBasis,
    ThreadHand,
    UnitError,
    UnsupportedFitError,
    UnsupportedHeadStyleError,
    UnsupportedStandardError,
    UnsupportedThreadClassError,
    UnsupportedThreadError,
    clearance_hole,
    counterbore_dimensions,
    countersink_dimensions,
    get_fastener_standard,
    get_head,
    get_recess,
    get_tool_clearance,
    min_thread_engagement,
    normalize_length,
    resolve_thread,
    select_fastener_result,
    tap_drill,
    tool_clearance_dimensions,
)
from bom.imperial import (
    THREADS_IMPERIAL,
    clearance_hole_imperial,
    counterbore_dimensions_imperial,
    countersink_dimensions_imperial,
    head_dimensions_imperial,
    min_thread_engagement_imperial,
    tap_drill_imperial,
    tool_clearance_dimensions_imperial,
)
from bom.standards import LengthUnit, RecessStyle


METRIC_GOLDEN = (
    # designation, pitch, close, normal, loose, tap, cap diameter, cap height, hex
    ("M2", 0.40, 2.2, 2.4, 2.6, 1.6, 3.8, 2.0, 1.5),
    ("M2.5", 0.45, 2.7, 2.9, 3.1, 2.05, 4.5, 2.5, 2.0),
    ("M3", 0.50, 3.2, 3.4, 3.6, 2.5, 5.5, 3.0, 2.5),
    ("M4", 0.70, 4.3, 4.5, 4.8, 3.3, 7.0, 4.0, 3.0),
    ("M5", 0.80, 5.3, 5.5, 5.8, 4.2, 8.5, 5.0, 4.0),
    ("M6", 1.00, 6.4, 6.6, 7.0, 5.0, 10.0, 6.0, 5.0),
    ("M8", 1.25, 8.4, 9.0, 10.0, 6.8, 13.0, 8.0, 6.0),
    ("M10", 1.50, 10.5, 11.0, 12.0, 8.5, 16.0, 10.0, 8.0),
    ("M12", 1.75, 13.0, 13.5, 15.0, 10.2, 18.0, 12.0, 10.0),
)


@pytest.mark.parametrize(
    (
        "designation",
        "pitch",
        "close",
        "normal",
        "loose",
        "tap",
        "cap_diameter",
        "cap_height",
        "hex_size",
    ),
    METRIC_GOLDEN,
)
def test_metric_golden_matrix(
    designation: str,
    pitch: float,
    close: float,
    normal: float,
    loose: float,
    tap: float,
    cap_diameter: float,
    cap_height: float,
    hex_size: float,
) -> None:
    record = get_fastener_standard(designation)
    assert record.schema_version == "1.0.0"
    assert record.thread.pitch.mm == pitch
    assert clearance_hole(designation, "close") == close
    assert clearance_hole(designation, "normal") == normal
    assert clearance_hole(designation, "loose") == loose
    assert tap_drill(designation) == tap

    cap = get_head(designation, standard="ISO 4762")
    assert cap.maximum_diameter.mm == cap_diameter
    assert cap.maximum_height.mm == cap_height
    assert cap.drive_size.mm == hex_size
    assert cap.standard.designation == "ISO 4762"
    assert cap.standard.basis is StandardBasis.NORMATIVE

    counterbore_diameter, counterbore_depth = counterbore_dimensions(designation)
    countersink_diameter, countersink_angle = countersink_dimensions(designation)
    tool_diameter, tool_depth = tool_clearance_dimensions(
        designation,
        standard="ISO 4762",
    )
    assert counterbore_diameter >= cap_diameter
    assert counterbore_depth > cap_height
    assert countersink_diameter > record.thread.major_diameter.mm
    assert countersink_angle == 90.0
    assert tool_diameter >= cap_diameter
    assert tool_depth > cap_height
    assert min_thread_engagement(designation) == pytest.approx(3.0 * pitch)


IMPERIAL_GOLDEN = (
    # alias, canonical, tpi, major inch, close, normal, loose, tap inch
    ("4-40", "#4-40 UNC", 40, 0.112, 3.0, 3.3, 3.6, 0.0890),
    ("6-32", "#6-32 UNC", 32, 0.138, 3.7, 4.0, 4.4, 0.1065),
    ("8-32", "#8-32 UNC", 32, 0.164, 4.4, 4.7, 5.1, 0.1360),
    ("10-24", "#10-24 UNC", 24, 0.190, 5.1, 5.4, 5.8, 0.1495),
    ("10-32", "#10-32 UNF", 32, 0.190, 5.1, 5.4, 5.8, 0.1590),
    ("1/4-20", "1/4-20 UNC", 20, 0.250, 6.8, 7.1, 7.5, 0.2010),
    ("1/4-28", "1/4-28 UNF", 28, 0.250, 6.8, 7.1, 7.5, 0.2130),
    ("5/16-18", "5/16-18 UNC", 18, 0.3125, 8.4, 8.8, 9.2, 0.2570),
    ("5/16-24", "5/16-24 UNF", 24, 0.3125, 8.4, 8.8, 9.2, 0.2720),
    ("3/8-16", "3/8-16 UNC", 16, 0.375, 10.0, 10.5, 11.0, 0.3125),
    ("3/8-24", "3/8-24 UNF", 24, 0.375, 10.0, 10.5, 11.0, 0.3320),
)


@pytest.mark.parametrize(
    (
        "alias",
        "canonical",
        "tpi",
        "major_in",
        "close",
        "normal",
        "loose",
        "tap_in",
    ),
    IMPERIAL_GOLDEN,
)
def test_unified_inch_golden_matrix(
    alias: str,
    canonical: str,
    tpi: int,
    major_in: float,
    close: float,
    normal: float,
    loose: float,
    tap_in: float,
) -> None:
    record = get_fastener_standard(alias)
    assert record.thread.designation == canonical
    assert record.thread.series in {"UNC", "UNF"}
    assert record.thread.threads_per_inch == tpi
    assert record.thread.major_diameter.source_unit is LengthUnit.INCH
    assert record.thread.major_diameter.source_value == major_in
    assert record.thread.major_diameter.mm == pytest.approx(major_in * 25.4)
    assert record.thread.pitch.source_unit is LengthUnit.INCH
    assert record.thread.pitch.source_value == pytest.approx(1.0 / tpi)
    assert record.thread.pitch.mm == pytest.approx(25.4 / tpi)
    assert clearance_hole_imperial(alias, "close") == close
    assert clearance_hole_imperial(alias, "normal") == normal
    assert clearance_hole_imperial(alias, "loose") == loose
    assert tap_drill_imperial(alias) == pytest.approx(tap_in * 25.4)
    assert record.tap_drill.diameter.source_unit is LengthUnit.INCH
    assert record.tap_drill.source.basis is StandardBasis.MANUFACTURING_POLICY

    head_diameter, head_height = head_dimensions_imperial(alias)
    counterbore_diameter, counterbore_depth = counterbore_dimensions_imperial(alias)
    countersink_diameter, countersink_angle = countersink_dimensions_imperial(alias)
    tool_diameter, tool_depth = tool_clearance_dimensions_imperial(alias)
    assert counterbore_diameter > head_diameter
    assert counterbore_depth > head_height
    assert countersink_diameter > record.thread.major_diameter.mm
    assert countersink_angle == 82.0
    assert tool_diameter == counterbore_diameter
    assert tool_depth > head_height
    assert min_thread_engagement_imperial(alias) == pytest.approx(3.0 * 25.4 / tpi)


@pytest.mark.parametrize(
    ("coarse", "fine"),
    (
        ("10-24", "10-32"),
        ("1/4-20", "1/4-28"),
        ("5/16-18", "5/16-24"),
        ("3/8-16", "3/8-24"),
    ),
)
def test_unc_and_unf_keep_shared_nominal_but_distinct_pitch_and_tap(
    coarse: str,
    fine: str,
) -> None:
    unc = get_fastener_standard(coarse)
    unf = get_fastener_standard(fine)
    assert unc.thread.series == "UNC"
    assert unf.thread.series == "UNF"
    assert unc.thread.major_diameter.mm == unf.thread.major_diameter.mm
    assert unc.clearance == unf.clearance
    assert unc.heads == unf.heads
    assert unc.thread.pitch.mm != unf.thread.pitch.mm
    assert unc.tap_drill.diameter.mm != unf.tap_drill.diameter.mm


def test_standard_metadata_and_policy_are_not_conflated() -> None:
    metric = get_fastener_standard("M8")
    assert metric.thread.source.designation == "ISO 262"
    assert metric.thread.hand_source.designation == "ISO 261"
    assert metric.thread.class_source.designation == "ISO 965-1"
    assert metric.clearance.source.designation == "ISO 273"
    assert metric.tap_drill.source is not metric.clearance.source
    assert metric.tap_drill.source.basis is StandardBasis.MANUFACTURING_POLICY
    assert get_head("M8", standard="ISO 4762").standard.basis is StandardBasis.NORMATIVE
    assert get_head("M8", style="button").standard.basis is StandardBasis.MANUFACTURING_POLICY

    unified = get_fastener_standard("1/4-20")
    assert unified.thread.source.designation == "ASME B1.1"
    assert unified.thread.hand_source.designation == "ASME B1.1"
    assert unified.thread.class_source.designation == "ASME B1.1"
    assert unified.clearance.source.basis is StandardBasis.MANUFACTURING_POLICY
    assert unified.tap_drill.source.basis is StandardBasis.MANUFACTURING_POLICY


def test_thread_hand_and_classes_are_explicit() -> None:
    metric = resolve_thread(
        "M6x1",
        hand="LH",
        external_class="6h",
        internal_class="5H",
    )
    assert metric.hand is ThreadHand.LEFT
    assert metric.external_class == "6h"
    assert metric.internal_class == "5H"

    unified = resolve_thread(
        "1/4-28 UNF",
        hand="right",
        external_class="3A",
        internal_class="3B",
    )
    assert unified.hand is ThreadHand.RIGHT
    assert unified.external_class == "3A"
    assert unified.internal_class == "3B"

    with pytest.raises(UnsupportedThreadClassError):
        resolve_thread("M6", external_class="2A")
    with pytest.raises(UnsupportedThreadClassError):
        resolve_thread("1/4-20", internal_class="6H")


def test_normalization_requires_units_and_happens_once() -> None:
    normalized = normalize_length(0.25, "in")
    assert normalized.source_value == 0.25
    assert normalized.source_unit is LengthUnit.INCH
    assert normalized.conversion_factor_to_mm == 25.4
    assert normalized.mm == 6.35

    with pytest.raises(UnitError, match="unit is required"):
        normalize_length(1.0, None)
    with pytest.raises(DoubleNormalizationError, match="already normalized"):
        normalize_length(normalized, "mm")  # type: ignore[arg-type]
    with pytest.raises(UnitError):
        normalize_length(1.0, "mil")
    with pytest.raises(UnitError):
        normalize_length(True, "mm")


@pytest.mark.parametrize("thread", ("M7", "M9", "M11", "M3x0.35", "#12-24"))
def test_unsupported_threads_are_rejected_without_substitution(thread: str) -> None:
    with pytest.raises(UnsupportedThreadError, match="no fastener was substituted"):
        get_fastener_standard(thread)


@pytest.mark.parametrize("fit", ("sloppy", "default", "", "interference"))
def test_invalid_clearance_fit_never_falls_back_to_normal(fit: str) -> None:
    with pytest.raises(UnsupportedFitError):
        clearance_hole("M3", fit)
    with pytest.raises(UnsupportedFitError):
        clearance_hole_imperial("10-32", fit)


def test_standard_and_head_resolution_is_truthful() -> None:
    assert get_head("M3", standard="ISO 7380-1").standard.designation == "ISO 7380-1"
    with pytest.raises(AmbiguousDesignationError, match="incomplete"):
        get_head("M3", standard="ISO 7380")
    with pytest.raises(UnsupportedStandardError):
        get_head("M2", standard="ISO 7380-1")
    with pytest.raises(UnsupportedStandardError):
        get_head("M8", standard="ISO 7380-1")
    with pytest.raises(UnsupportedStandardError):
        get_head("M3", standard="DIN 912")
    with pytest.raises(AmbiguousDesignationError, match="exactly one"):
        get_head("M3")
    with pytest.raises(AmbiguousDesignationError, match="exactly one"):
        get_head("M3", standard="ISO 4762", style="cap")
    with pytest.raises(UnsupportedHeadStyleError):
        get_head("1/4-20", style="button")


def test_catalog_and_records_are_immutable() -> None:
    record = get_fastener_standard("M3")
    stack = JointStack([1.0, 2.0], 3.0)
    with pytest.raises(FrozenInstanceError):
        record.thread.series = "fine"  # type: ignore[misc]
    with pytest.raises(TypeError):
        FASTENER_STANDARDS["M7"] = record  # type: ignore[index]
    with pytest.raises(TypeError):
        THREADS["M3"] = THREADS["M3"]  # type: ignore[index]
    with pytest.raises(TypeError, match="immutable"):
        stack.layers_mm.append(3.0)


def test_legacy_views_are_derived_and_compatible() -> None:
    assert THREADS["M2.5"] == (2.5, 0.45, 2.7, 2.9, 2.05)
    assert THREADS["M6"] == (6.0, 1.0, 6.4, 6.6, 5.0)
    assert THREADS["M12"] == (12.0, 1.75, 13.0, 13.5, 10.2)
    assert HEADS[("ISO 4762", "M3")] == (5.5, 3.0)
    assert HEADS[("ISO 7380", "M3")] == (5.7, 1.65)
    assert THREADS_IMPERIAL["4-40"] == (2.845, 0.635, 3.0, 3.3)
    assert THREADS_IMPERIAL["1/4-20"] == (6.35, 1.27, 6.8, 7.1)


def test_typed_selection_distinguishes_no_length_from_invalid_input() -> None:
    selected = select_fastener_result(
        JointStack([4.0], 10.0),
        "M12",
        head="cap",
        standard="ISO 4762",
        hand="LH",
    )
    assert selected.status is SelectionStatus.SELECTED
    assert selected.selection is not None
    assert selected.selection.thread.hand is ThreadHand.LEFT
    assert selected.selection.length.mm == 10.0
    assert selected.selection.head.standard.designation == "ISO 4762"

    no_length = select_fastener_result(JointStack([100.0], 1.0), "M3")
    assert no_length.status is SelectionStatus.NO_STANDARD_LENGTH
    assert no_length.selection is None
    assert no_length.reason is not None

    with pytest.raises(UnsupportedThreadError):
        select_fastener_result(JointStack([2.0], 4.0), "M7")
    with pytest.raises(UnsupportedHeadStyleError):
        select_fastener_result(JointStack([2.0], 4.0), "M3", head="pan")
    with pytest.raises(UnsupportedStandardError):
        select_fastener_result(
            JointStack([2.0], 4.0),
            "M3",
            head="cap",
            standard="DIN 912",
        )


def test_recess_and_tool_records_preserve_policy_provenance() -> None:
    recess = get_recess("M6", RecessStyle.COUNTERBORE)
    tool = get_tool_clearance("M6", standard="ISO 4762")
    assert recess.source.basis is StandardBasis.MANUFACTURING_POLICY
    assert recess.diameter.source is recess.source
    assert tool.source.basis is StandardBasis.MANUFACTURING_POLICY
    assert tool.access_diameter.source is tool.source
