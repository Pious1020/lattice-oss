"""Metric fastener compatibility API derived from :mod:`bom.standards`.

New code should use the immutable records in ``bom.standards``.  The tuple
tables remain read-only compatibility views for existing Lattice consumers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from types import MappingProxyType
from typing import Never

from .standards import (
    METRIC_DESIGNATIONS,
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
)


_METRIC_RECORDS = tuple(get_fastener_standard(name) for name in METRIC_DESIGNATIONS)

# Legacy thread -> (nominal_dia, pitch, clearance_close, clearance_normal, tap_drill).
# Loose clearance and provenance are available through the canonical API.
THREADS = MappingProxyType(
    {
        record.thread.designation: (
            record.thread.major_diameter.mm,
            record.thread.pitch.mm,
            record.clearance.close.mm,
            record.clearance.normal.mm,
            record.tap_drill.diameter.mm,
        )
        for record in _METRIC_RECORDS
    }
)


def _legacy_heads() -> MappingProxyType[tuple[str, str], tuple[float, float]]:
    values: dict[tuple[str, str], tuple[float, float]] = {}
    for record in _METRIC_RECORDS:
        thread = record.thread.designation
        for head in record.heads:
            dimensions = (head.maximum_diameter.mm, head.maximum_height.mm)
            values[(head.standard.designation, thread)] = dimensions
            # Historical consumers use the incomplete ISO 7380 label.  Keep it
            # as a read-only lookup alias, while strict get_head() rejects that
            # ambiguous name and canonical selections emit the exact source.
            if head.style is HeadStyle.BUTTON and thread in {
                "M2",
                "M2.5",
                "M3",
                "M4",
                "M5",
                "M6",
            }:
                values[("ISO 7380", thread)] = dimensions
    return MappingProxyType(values)


HEADS = _legacy_heads()

STANDARD_LENGTHS = (4, 5, 6, 8, 10, 12, 16, 20, 25, 30, 35, 40, 45, 50)

# Controlled vendor/process defaults retained for legacy users.  They are not
# represented as ISO dimensional facts.
HEAT_SET_INSERTS = MappingProxyType(
    {
        "M2": (3.0, 3.2, 6.4),
        "M2.5": (3.4, 3.6, 7.2),
        "M3": (3.8, 4.0, 8.0),
        "M4": (4.7, 5.6, 11.2),
        "M5": (5.8, 6.4, 12.8),
        "M6": (8.0, 8.0, 16.0),
    }
)

# ISO 7089 compatibility values: thread -> (outside diameter, thickness), mm.
WASHERS = MappingProxyType(
    {
        "M2": (5.0, 0.3),
        "M2.5": (6.0, 0.5),
        "M3": (7.0, 0.5),
        "M4": (9.0, 0.8),
        "M5": (10.0, 1.0),
        "M6": (12.0, 1.6),
        "M8": (16.0, 1.6),
        "M10": (20.0, 2.0),
        "M12": (24.0, 2.5),
    }
)

# ISO 4032 compatibility values: thread -> (width across flats, height), mm.
NUTS = MappingProxyType(
    {
        "M2": (4.0, 1.6),
        "M2.5": (5.0, 2.0),
        "M3": (5.5, 2.4),
        "M4": (7.0, 3.2),
        "M5": (8.0, 4.7),
        "M6": (10.0, 5.2),
        "M8": (13.0, 6.8),
        "M10": (16.0, 8.4),
        "M12": (18.0, 10.8),
    }
)


class _FrozenFloatList(list[float]):
    """List-compatible immutable sequence for the legacy JointStack surface."""

    @staticmethod
    def _immutable(*_args: object, **_kwargs: object) -> Never:
        raise TypeError("joint-stack layers are immutable")

    __delitem__ = _immutable
    __iadd__ = _immutable
    __imul__ = _immutable
    __setitem__ = _immutable
    append = _immutable
    clear = _immutable
    extend = _immutable
    insert = _immutable
    pop = _immutable
    remove = _immutable
    reverse = _immutable
    sort = _immutable


@dataclass(frozen=True, slots=True)
class JointStack:
    """Immutable clamped layers followed by the available threaded depth."""

    layers_mm: list[float]
    thread_engagement_target_mm: float

    def __post_init__(self) -> None:
        try:
            raw_layers = tuple(self.layers_mm)
        except TypeError as exc:
            raise ValueError("joint-stack layers must be finite non-negative lengths") from exc
        if any(isinstance(value, bool) for value in raw_layers):
            raise ValueError("joint-stack layers must be finite non-negative lengths")
        try:
            layers = tuple(float(value) for value in raw_layers)
        except (TypeError, ValueError) as exc:
            raise ValueError("joint-stack layers must be finite non-negative lengths") from exc
        if not layers:
            raise ValueError("joint stack must contain at least one layer")
        if any(not math.isfinite(value) or value < 0 for value in layers):
            raise ValueError("joint-stack layers must be finite non-negative lengths")
        if isinstance(self.thread_engagement_target_mm, bool):
            raise ValueError("thread engagement target must be finite and greater than zero")
        try:
            target = float(self.thread_engagement_target_mm)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "thread engagement target must be finite and greater than zero"
            ) from exc
        if not math.isfinite(target) or target <= 0:
            raise ValueError("thread engagement target must be finite and greater than zero")
        object.__setattr__(self, "layers_mm", _FrozenFloatList(layers))
        object.__setattr__(self, "thread_engagement_target_mm", target)

    @property
    def grip_mm(self) -> float:
        return sum(self.layers_mm)


def _metric_record(thread: str):
    record = get_fastener_standard(thread)
    if record.thread.system is not ThreadSystem.ISO_METRIC:
        raise UnsupportedThreadError(
            f"{thread!r} is not metric; use bom.imperial for unified-inch lengths"
        )
    return record


def clearance_hole(
    thread: str,
    fit: str | ClearanceFit = ClearanceFit.NORMAL,
) -> float:
    """Return the selected ISO 273 clearance diameter in millimetres."""

    _metric_record(thread)
    return get_clearance(thread, fit).mm


def tap_drill(thread: str) -> float:
    """Return the controlled Lattice tap-drill policy diameter in millimetres."""

    _metric_record(thread)
    return get_tap_drill(thread).diameter.mm


def head_dimensions(
    thread: str,
    *,
    standard: str | None = None,
    style: str | HeadStyle | None = None,
) -> tuple[float, float]:
    """Return maximum head diameter and height for an exact selection."""

    _metric_record(thread)
    head = get_head(thread, standard=standard, style=style)
    return head.maximum_diameter.mm, head.maximum_height.mm


def counterbore_dimensions(thread: str) -> tuple[float, float]:
    """Return policy counterbore diameter and depth in millimetres."""

    _metric_record(thread)
    recess = get_recess(thread, RecessStyle.COUNTERBORE)
    assert recess.depth is not None
    return recess.diameter.mm, recess.depth.mm


def countersink_dimensions(thread: str) -> tuple[float, float]:
    """Return policy countersink major diameter and included angle."""

    _metric_record(thread)
    recess = get_recess(thread, RecessStyle.COUNTERSINK)
    assert recess.included_angle_degrees is not None
    return recess.diameter.mm, recess.included_angle_degrees


def tool_clearance_dimensions(
    thread: str,
    *,
    standard: str | None = None,
    style: str | HeadStyle | None = None,
) -> tuple[float, float]:
    """Return policy access diameter and minimum axial clearance."""

    _metric_record(thread)
    profile = get_tool_clearance(thread, standard=standard, style=style)
    return profile.access_diameter.mm, profile.minimum_axial_clearance.mm


def min_thread_engagement(thread: str) -> float:
    """Return the controlled minimum engagement depth for a metric thread."""

    record = _metric_record(thread)
    return record.engagement.minimum_depth_mm(record.thread)


def required_length(stack: JointStack, thread: str) -> tuple[float, float]:
    """Return the inclusive minimum/maximum screw-length window in millimetres."""

    lo = stack.grip_mm + min_thread_engagement(thread)
    hi = stack.grip_mm + stack.thread_engagement_target_mm
    return lo, hi


def select_screw_length(stack: JointStack, thread: str) -> float | None:
    """Return the shortest fitting standard metric length, or ``None``."""

    lo, hi = required_length(stack, thread)
    for length in STANDARD_LENGTHS:
        if lo <= length <= hi:
            return float(length)
    return None


__all__ = [
    "HEADS",
    "HEAT_SET_INSERTS",
    "NUTS",
    "STANDARD_LENGTHS",
    "THREADS",
    "WASHERS",
    "JointStack",
    "clearance_hole",
    "counterbore_dimensions",
    "countersink_dimensions",
    "head_dimensions",
    "min_thread_engagement",
    "required_length",
    "select_screw_length",
    "tap_drill",
    "tool_clearance_dimensions",
]
