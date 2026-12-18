"""Unified-inch compatibility API derived from :mod:`bom.standards`."""

from __future__ import annotations

from types import MappingProxyType

from bom.fasteners import JointStack, THREADS
from bom.standards import (
    ClearanceFit,
    HeadStyle,
    RecessStyle,
    ThreadSystem,
    UnsupportedThreadError,
    get_clearance,
    get_fastener_standard,
    get_head,
    get_recess,
    get_tap_drill,
    get_tool_clearance,
    normalize_length,
)


IMPERIAL_THREADS = (
    "4-40",
    "6-32",
    "8-32",
    "10-24",
    "10-32",
    "1/4-20",
    "1/4-28",
    "5/16-18",
    "5/16-24",
    "3/8-16",
    "3/8-24",
)


def _imperial_record(thread: str):
    record = get_fastener_standard(thread)
    if record.thread.system is not ThreadSystem.UNIFIED_INCH:
        raise UnsupportedThreadError(
            f"{thread!r} is not a unified-inch thread; use bom.fasteners"
        )
    return record


# Legacy thread -> (major_dia_mm, pitch_mm, clearance_close_mm,
# clearance_normal_mm).  Values are generated from canonical records; full
# precision, loose clearance, TPI, classes, hand, and provenance live there.
THREADS_IMPERIAL = MappingProxyType(
    {
        alias: (
            round(_imperial_record(alias).thread.major_diameter.mm, 3),
            round(_imperial_record(alias).thread.pitch.mm, 3),
            _imperial_record(alias).clearance.close.mm,
            _imperial_record(alias).clearance.normal.mm,
        )
        for alias in IMPERIAL_THREADS
    }
)

STANDARD_LENGTHS_INCH = (0.25, 0.375, 0.5, 0.625, 0.75, 1.0)


def in_to_mm(inches: float) -> float:
    """Convert an explicit inch scalar to millimetres exactly once."""

    return normalize_length(inches, "in").mm


def mm_to_in(mm: float) -> float:
    """Convert an explicit millimetre scalar to inches."""

    return normalize_length(mm, "mm").mm / 25.4


def clearance_hole_imperial(
    thread: str,
    fit: str | ClearanceFit = ClearanceFit.NORMAL,
) -> float:
    _imperial_record(thread)
    return get_clearance(thread, fit).mm


def tap_drill_imperial(thread: str) -> float:
    _imperial_record(thread)
    return get_tap_drill(thread).diameter.mm


def head_dimensions_imperial(thread: str) -> tuple[float, float]:
    _imperial_record(thread)
    head = get_head(thread, style=HeadStyle.SOCKET_CAP)
    return head.maximum_diameter.mm, head.maximum_height.mm


def counterbore_dimensions_imperial(thread: str) -> tuple[float, float]:
    _imperial_record(thread)
    recess = get_recess(thread, RecessStyle.COUNTERBORE)
    assert recess.depth is not None
    return recess.diameter.mm, recess.depth.mm


def countersink_dimensions_imperial(thread: str) -> tuple[float, float]:
    _imperial_record(thread)
    recess = get_recess(thread, RecessStyle.COUNTERSINK)
    assert recess.included_angle_degrees is not None
    return recess.diameter.mm, recess.included_angle_degrees


def tool_clearance_dimensions_imperial(thread: str) -> tuple[float, float]:
    _imperial_record(thread)
    profile = get_tool_clearance(thread, style=HeadStyle.SOCKET_CAP)
    return profile.access_diameter.mm, profile.minimum_axial_clearance.mm


def min_thread_engagement_imperial(thread: str) -> float:
    """Return the controlled minimum engagement depth in millimetres."""

    record = _imperial_record(thread)
    return record.engagement.minimum_depth_mm(record.thread)


def select_screw_length_imperial(stack: JointStack, thread: str) -> float | None:
    lo = stack.grip_mm + min_thread_engagement_imperial(thread)
    hi = stack.grip_mm + stack.thread_engagement_target_mm
    for length_in in STANDARD_LENGTHS_INCH:
        length_mm = in_to_mm(length_in)
        if lo <= length_mm <= hi:
            return length_mm
    return None


def nearest_metric_equivalent(imperial_thread: str) -> str:
    """Return an explicit advisory size suggestion; never used for selection.

    The caller asked for an approximation by invoking this function.  Canonical
    resolution and every selection path reject unsupported threads instead of
    calling it implicitly.
    """

    major_dia = _imperial_record(imperial_thread).thread.major_diameter.mm
    return min(
        THREADS,
        key=lambda metric_thread: (
            abs(major_dia - THREADS[metric_thread][0]),
            THREADS[metric_thread][0],
        ),
    )


__all__ = [
    "IMPERIAL_THREADS",
    "STANDARD_LENGTHS_INCH",
    "THREADS_IMPERIAL",
    "clearance_hole_imperial",
    "counterbore_dimensions_imperial",
    "countersink_dimensions_imperial",
    "head_dimensions_imperial",
    "in_to_mm",
    "min_thread_engagement_imperial",
    "mm_to_in",
    "nearest_metric_equivalent",
    "select_screw_length_imperial",
    "tap_drill_imperial",
    "tool_clearance_dimensions_imperial",
]
