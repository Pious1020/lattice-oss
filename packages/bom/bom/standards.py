"""Immutable, sourced fastener standards and manufacturing-policy data.

The catalog deliberately separates normative standard values from Lattice
manufacturing defaults.  Every dimensional value records its source unit and
the single conversion used to normalize it to millimetres.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Final, TypeVar


class FastenerStandardsError(ValueError):
    """Base class for deterministic fastener-catalog errors."""


class UnsupportedThreadError(FastenerStandardsError):
    """Raised when a thread designation is not in the controlled catalog."""


class UnsupportedFitError(FastenerStandardsError):
    """Raised when a clearance-fit name is not supported."""


class UnsupportedStandardError(FastenerStandardsError):
    """Raised when a requested product standard is unavailable for a thread."""


class UnsupportedHeadStyleError(FastenerStandardsError):
    """Raised when a requested head style is unavailable for a thread."""


class UnsupportedThreadClassError(FastenerStandardsError):
    """Raised when a thread class is not allowed by the catalog record."""


class UnsupportedHandError(FastenerStandardsError):
    """Raised when a thread handedness is not supported."""


class AmbiguousDesignationError(FastenerStandardsError):
    """Raised when a shorthand standard name does not select one product."""


class UnitError(FastenerStandardsError):
    """Raised for missing, unknown, or invalid dimensional units."""


class DoubleNormalizationError(UnitError):
    """Raised when an already-normalized value is normalized again."""


class StandardBasis(str, Enum):
    NORMATIVE = "normative_standard"
    MANUFACTURING_POLICY = "lattice_manufacturing_policy"
    INPUT = "caller_input"


class LengthUnit(str, Enum):
    MM = "mm"
    INCH = "in"


class ThreadSystem(str, Enum):
    ISO_METRIC = "iso_metric"
    UNIFIED_INCH = "unified_inch"


class ThreadHand(str, Enum):
    RIGHT = "RH"
    LEFT = "LH"


class ClearanceFit(str, Enum):
    CLOSE = "close"
    NORMAL = "normal"
    LOOSE = "loose"


class HeadStyle(str, Enum):
    SOCKET_CAP = "cap"
    BUTTON = "button"
    COUNTERSUNK = "countersunk"


class RecessStyle(str, Enum):
    COUNTERBORE = "counterbore"
    COUNTERSINK = "countersink"


@dataclass(frozen=True, slots=True)
class StandardRef:
    publisher: str
    designation: str
    edition: str
    title: str
    source_url: str
    basis: StandardBasis
    table_or_series: str | None = None
    note: str | None = None


ISO_273: Final = StandardRef(
    publisher="ISO",
    designation="ISO 273",
    edition="1979",
    title="Fasteners — Clearance holes for bolts and screws",
    source_url="https://www.iso.org/standard/4183.html",
    basis=StandardBasis.NORMATIVE,
    table_or_series="fine/medium/coarse clearance-hole series",
)
ISO_261: Final = StandardRef(
    publisher="ISO",
    designation="ISO 261",
    edition="1998",
    title="ISO general purpose metric screw threads — General plan",
    source_url="https://www.iso.org/standard/4165.html",
    basis=StandardBasis.NORMATIVE,
    table_or_series="coarse-pitch series",
)
ISO_262: Final = StandardRef(
    publisher="ISO",
    designation="ISO 262",
    edition="2023",
    title="ISO general purpose metric screw threads — Selected sizes",
    source_url="https://www.iso.org/standard/85105.html",
    basis=StandardBasis.NORMATIVE,
    table_or_series="selected coarse-pitch sizes",
)
ISO_4762: Final = StandardRef(
    publisher="ISO",
    designation="ISO 4762",
    edition="2004",
    title="Hexagon socket head cap screws",
    source_url="https://www.iso.org/standard/34460.html",
    basis=StandardBasis.NORMATIVE,
)
ISO_965_1: Final = StandardRef(
    publisher="ISO",
    designation="ISO 965-1",
    edition="2026",
    title="ISO general purpose metric screw thread tolerances — Principles and data",
    source_url="https://www.iso.org/standard/87889.html",
    basis=StandardBasis.NORMATIVE,
    table_or_series="thread tolerance classes",
)
ISO_7380_1: Final = StandardRef(
    publisher="ISO",
    designation="ISO 7380-1",
    edition="2022",
    title="Button head screws — Part 1: Hexagon socket button head screws",
    source_url="https://www.iso.org/standard/78699.html",
    basis=StandardBasis.NORMATIVE,
    note="The active product range begins at M3.",
)
ASME_B1_1: Final = StandardRef(
    publisher="ASME",
    designation="ASME B1.1",
    edition="2024",
    title="Unified Inch Screw Threads (UN and UNR Thread Form)",
    source_url=(
        "https://www.asme.org/codes-standards/find-codes-standards/"
        "b1-1-unified-inch-screw-threads-un-unr-thread-form"
    ),
    basis=StandardBasis.NORMATIVE,
    table_or_series="UNC/UNF designation, pitch, hand, and class semantics",
)
LATTICE_POLICY: Final = StandardRef(
    publisher="Lattice",
    designation="LATTICE-FASTENER-POLICY",
    edition="2026-07-15",
    title="Controlled fastener manufacturing defaults",
    source_url="repository:packages/bom/bom/standards.py",
    basis=StandardBasis.MANUFACTURING_POLICY,
    note=(
        "Tap drills, process clearances, recess allowances, and driver envelopes "
        "are controlled product policy, not claims about a normative standard."
    ),
)
CALLER_INPUT: Final = StandardRef(
    publisher="caller",
    designation="EXPLICIT-INPUT",
    edition="1",
    title="Explicit caller-provided dimensional input",
    source_url="runtime:caller",
    basis=StandardBasis.INPUT,
)


@dataclass(frozen=True, slots=True)
class NormalizedLength:
    """A length converted to millimetres exactly once."""

    source_value: float
    source_unit: LengthUnit
    mm: float
    conversion_factor_to_mm: float
    source: StandardRef

    def __post_init__(self) -> None:
        values = (self.source_value, self.mm, self.conversion_factor_to_mm)
        if not all(math.isfinite(value) for value in values):
            raise UnitError("length values and conversion factor must be finite")
        if self.source_value <= 0 or self.mm <= 0:
            raise UnitError("fastener dimensions must be greater than zero")
        expected = self.source_value * self.conversion_factor_to_mm
        if not math.isclose(self.mm, expected, rel_tol=0.0, abs_tol=1e-12):
            raise UnitError("normalized millimetres do not match source value and unit")


def _parse_unit(unit: str | LengthUnit | None) -> LengthUnit:
    if isinstance(unit, LengthUnit):
        return unit
    if unit is None:
        raise UnitError("length unit is required; use 'mm' or 'in'")
    if not isinstance(unit, str):
        raise UnitError(f"length unit must be a string, got {type(unit).__name__}")
    normalized = unit.strip().lower()
    aliases = {
        "mm": LengthUnit.MM,
        "millimeter": LengthUnit.MM,
        "millimeters": LengthUnit.MM,
        "millimetre": LengthUnit.MM,
        "millimetres": LengthUnit.MM,
        "in": LengthUnit.INCH,
        "inch": LengthUnit.INCH,
        "inches": LengthUnit.INCH,
    }
    try:
        return aliases[normalized]
    except KeyError as exc:
        raise UnitError(f"unsupported length unit {unit!r}; use 'mm' or 'in'") from exc


def normalize_length(
    value: float,
    unit: str | LengthUnit | None,
    *,
    source: StandardRef = CALLER_INPUT,
) -> NormalizedLength:
    """Normalize an explicit-unit scalar and preserve its source representation."""

    if isinstance(value, NormalizedLength):
        raise DoubleNormalizationError("value is already normalized to millimetres")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise UnitError(f"length must be a number, got {type(value).__name__}")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise UnitError("length must be finite")
    parsed_unit = _parse_unit(unit)
    factor = 1.0 if parsed_unit is LengthUnit.MM else 25.4
    return NormalizedLength(
        source_value=numeric,
        source_unit=parsed_unit,
        mm=numeric * factor,
        conversion_factor_to_mm=factor,
        source=source,
    )


def _mm(value: float, source: StandardRef) -> NormalizedLength:
    return normalize_length(value, LengthUnit.MM, source=source)


def _inch(value: float, source: StandardRef) -> NormalizedLength:
    return normalize_length(value, LengthUnit.INCH, source=source)


@dataclass(frozen=True, slots=True)
class ThreadProfile:
    designation: str
    nominal: str
    system: ThreadSystem
    series: str
    major_diameter: NormalizedLength
    pitch: NormalizedLength
    threads_per_inch: int | None
    source: StandardRef
    hand_source: StandardRef
    class_source: StandardRef
    default_hand: ThreadHand
    allowed_hands: tuple[ThreadHand, ...]
    default_external_class: str
    default_internal_class: str
    allowed_external_classes: tuple[str, ...]
    allowed_internal_classes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ClearanceProfile:
    close: NormalizedLength
    normal: NormalizedLength
    loose: NormalizedLength
    source: StandardRef

    def for_fit(self, fit: str | ClearanceFit) -> NormalizedLength:
        parsed = parse_clearance_fit(fit)
        return {
            ClearanceFit.CLOSE: self.close,
            ClearanceFit.NORMAL: self.normal,
            ClearanceFit.LOOSE: self.loose,
        }[parsed]


@dataclass(frozen=True, slots=True)
class TapDrillProfile:
    diameter: NormalizedLength
    tool_designation: str
    target_thread_percent: float | None
    source: StandardRef


@dataclass(frozen=True, slots=True)
class ToolClearanceProfile:
    access_diameter: NormalizedLength
    minimum_axial_clearance: NormalizedLength
    source: StandardRef


@dataclass(frozen=True, slots=True)
class HeadProfile:
    standard: StandardRef
    style: HeadStyle
    maximum_diameter: NormalizedLength
    maximum_height: NormalizedLength
    drive: str
    drive_size: NormalizedLength
    tool_clearance: ToolClearanceProfile


@dataclass(frozen=True, slots=True)
class RecessProfile:
    style: RecessStyle
    applies_to_head_style: HeadStyle
    diameter: NormalizedLength
    depth: NormalizedLength | None
    included_angle_degrees: float | None
    source: StandardRef


@dataclass(frozen=True, slots=True)
class EngagementPolicy:
    minimum_full_pitches: float
    source: StandardRef

    def minimum_depth_mm(self, thread: ThreadProfile) -> float:
        return self.minimum_full_pitches * thread.pitch.mm


@dataclass(frozen=True, slots=True)
class FastenerStandardRecord:
    schema_version: str
    thread: ThreadProfile
    aliases: tuple[str, ...]
    clearance: ClearanceProfile
    tap_drill: TapDrillProfile
    heads: tuple[HeadProfile, ...]
    recesses: tuple[RecessProfile, ...]
    engagement: EngagementPolicy
    sources: tuple[StandardRef, ...]

    def head_for_style(self, style: str | HeadStyle) -> HeadProfile:
        parsed = parse_head_style(style)
        matches = tuple(head for head in self.heads if head.style is parsed)
        if not matches:
            raise UnsupportedHeadStyleError(
                f"{parsed.value!r} head is unsupported for {self.thread.designation}"
            )
        if len(matches) != 1:
            standards = ", ".join(head.standard.designation for head in matches)
            raise AmbiguousDesignationError(
                f"{parsed.value!r} selects multiple standards for "
                f"{self.thread.designation}: {standards}"
            )
        return matches[0]

    def head_for_standard(self, standard: str) -> HeadProfile:
        normalized = _normalize_standard(standard)
        if normalized == "ISO7380":
            raise AmbiguousDesignationError(
                "'ISO 7380' is incomplete; request 'ISO 7380-1' explicitly"
            )
        matches = tuple(
            head
            for head in self.heads
            if normalized
            in {
                _normalize_standard(head.standard.designation),
                _normalize_standard(
                    f"{head.standard.designation}:{head.standard.edition}"
                ),
            }
        )
        if not matches:
            supported = ", ".join(head.standard.designation for head in self.heads)
            raise UnsupportedStandardError(
                f"standard {standard!r} is unsupported for {self.thread.designation}; "
                f"supported: {supported}"
            )
        return matches[0]

    def recess_for_style(self, style: str | RecessStyle) -> RecessProfile:
        parsed = parse_recess_style(style)
        matches = tuple(recess for recess in self.recesses if recess.style is parsed)
        if not matches:
            raise UnsupportedHeadStyleError(
                f"{parsed.value!r} recess is unsupported for {self.thread.designation}"
            )
        return matches[0]


@dataclass(frozen=True, slots=True)
class ResolvedThread:
    record: FastenerStandardRecord
    hand: ThreadHand
    external_class: str
    internal_class: str

    @property
    def designation(self) -> str:
        return self.record.thread.designation


_E = TypeVar("_E", bound=Enum)


def _parse_enum(
    value: str | _E,
    enum_type: type[_E],
    aliases: dict[str, _E],
    error_type: type[FastenerStandardsError],
    noun: str,
) -> _E:
    if isinstance(value, enum_type):
        return value
    if not isinstance(value, str):
        raise error_type(f"{noun} must be a string, got {type(value).__name__}")
    normalized = value.strip().lower().replace("-", "_").replace(" ", "_")
    try:
        return aliases[normalized]
    except KeyError as exc:
        supported = ", ".join(member.value for member in enum_type)
        raise error_type(
            f"unsupported {noun} {value!r}; expected one of: {supported}"
        ) from exc


def parse_clearance_fit(value: str | ClearanceFit) -> ClearanceFit:
    return _parse_enum(
        value,
        ClearanceFit,
        {
            "close": ClearanceFit.CLOSE,
            "fine": ClearanceFit.CLOSE,
            "normal": ClearanceFit.NORMAL,
            "medium": ClearanceFit.NORMAL,
            "loose": ClearanceFit.LOOSE,
            "coarse": ClearanceFit.LOOSE,
            "free": ClearanceFit.LOOSE,
        },
        UnsupportedFitError,
        "clearance fit",
    )


def parse_head_style(value: str | HeadStyle) -> HeadStyle:
    return _parse_enum(
        value,
        HeadStyle,
        {
            "cap": HeadStyle.SOCKET_CAP,
            "socket_cap": HeadStyle.SOCKET_CAP,
            "socket_head_cap": HeadStyle.SOCKET_CAP,
            "button": HeadStyle.BUTTON,
            "button_head": HeadStyle.BUTTON,
            "countersunk": HeadStyle.COUNTERSUNK,
            "flat": HeadStyle.COUNTERSUNK,
            "flat_head": HeadStyle.COUNTERSUNK,
        },
        UnsupportedHeadStyleError,
        "head style",
    )


def parse_recess_style(value: str | RecessStyle) -> RecessStyle:
    return _parse_enum(
        value,
        RecessStyle,
        {
            "counterbore": RecessStyle.COUNTERBORE,
            "counter_bore": RecessStyle.COUNTERBORE,
            "countersink": RecessStyle.COUNTERSINK,
            "counter_sink": RecessStyle.COUNTERSINK,
        },
        UnsupportedHeadStyleError,
        "recess style",
    )


def _parse_hand(value: str | ThreadHand) -> ThreadHand:
    return _parse_enum(
        value,
        ThreadHand,
        {
            "rh": ThreadHand.RIGHT,
            "right": ThreadHand.RIGHT,
            "right_hand": ThreadHand.RIGHT,
            "lh": ThreadHand.LEFT,
            "left": ThreadHand.LEFT,
            "left_hand": ThreadHand.LEFT,
        },
        UnsupportedHandError,
        "thread hand",
    )


def _normalize_designation(value: str) -> str:
    return re.sub(r"\s+", "", value.strip().upper().replace("×", "X"))


def _normalize_standard(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise UnsupportedStandardError("standard must be a non-empty string")
    return re.sub(r"[\s_-]+", "", value.strip().upper())


_METRIC_ROWS: Final = (
    # nominal, major, pitch, close, normal, loose, tap, cap dia, cap h, hex,
    # button dia, button h, button hex, counterbore dia, countersink dia
    ("M2", 2.0, 0.40, 2.2, 2.4, 2.6, 1.6, 3.8, 2.0, 1.5, 3.5, 1.3, 1.5, 4.4, 4.4),
    ("M2.5", 2.5, 0.45, 2.7, 2.9, 3.1, 2.05, 4.5, 2.5, 2.0, 4.7, 1.5, 2.0, 5.0, 5.0),
    ("M3", 3.0, 0.50, 3.2, 3.4, 3.6, 2.5, 5.5, 3.0, 2.5, 5.7, 1.65, 2.0, 6.0, 6.0),
    ("M4", 4.0, 0.70, 4.3, 4.5, 4.8, 3.3, 7.0, 4.0, 3.0, 7.6, 2.2, 2.5, 8.0, 8.0),
    ("M5", 5.0, 0.80, 5.3, 5.5, 5.8, 4.2, 8.5, 5.0, 4.0, 9.5, 2.75, 3.0, 10.0, 10.0),
    ("M6", 6.0, 1.00, 6.4, 6.6, 7.0, 5.0, 10.0, 6.0, 5.0, 10.5, 3.3, 4.0, 11.0, 12.0),
    ("M8", 8.0, 1.25, 8.4, 9.0, 10.0, 6.8, 13.0, 8.0, 6.0, 14.0, 4.4, 5.0, 14.5, 16.0),
    ("M10", 10.0, 1.50, 10.5, 11.0, 12.0, 8.5, 16.0, 10.0, 8.0, 17.5, 5.5, 6.0, 17.5, 20.0),
    ("M12", 12.0, 1.75, 13.0, 13.5, 15.0, 10.2, 18.0, 12.0, 10.0, 21.0, 6.6, 8.0, 20.0, 24.0),
)


def _tool_clearance(
    access_diameter_mm: float,
    minimum_axial_mm: float,
) -> ToolClearanceProfile:
    return ToolClearanceProfile(
        access_diameter=_mm(access_diameter_mm, LATTICE_POLICY),
        minimum_axial_clearance=_mm(minimum_axial_mm, LATTICE_POLICY),
        source=LATTICE_POLICY,
    )


def _metric_record(row: tuple[object, ...]) -> FastenerStandardRecord:
    (
        nominal,
        major,
        pitch,
        close,
        normal,
        loose,
        tap,
        cap_diameter,
        cap_height,
        cap_hex,
        button_diameter,
        button_height,
        button_hex,
        counterbore_diameter,
        countersink_diameter,
    ) = row
    nominal = str(nominal)
    numeric = tuple(
        float(value)
        for value in (
            major,
            pitch,
            close,
            normal,
            loose,
            tap,
            cap_diameter,
            cap_height,
            cap_hex,
            button_diameter,
            button_height,
            button_hex,
            counterbore_diameter,
            countersink_diameter,
        )
    )
    (
        major,
        pitch,
        close,
        normal,
        loose,
        tap,
        cap_diameter,
        cap_height,
        cap_hex,
        button_diameter,
        button_height,
        button_hex,
        counterbore_diameter,
        countersink_diameter,
    ) = numeric
    pitch_text = f"{pitch:g}"
    thread = ThreadProfile(
        designation=nominal,
        nominal=nominal,
        system=ThreadSystem.ISO_METRIC,
        series="coarse",
        major_diameter=_mm(major, ISO_261),
        pitch=_mm(pitch, ISO_261),
        threads_per_inch=None,
        source=ISO_262,
        hand_source=ISO_261,
        class_source=ISO_965_1,
        default_hand=ThreadHand.RIGHT,
        allowed_hands=(ThreadHand.RIGHT, ThreadHand.LEFT),
        default_external_class="6g",
        default_internal_class="6H",
        allowed_external_classes=("4g6g", "6g", "6h"),
        allowed_internal_classes=("5H", "6H", "7H"),
    )
    cap = HeadProfile(
        standard=ISO_4762,
        style=HeadStyle.SOCKET_CAP,
        maximum_diameter=_mm(cap_diameter, ISO_4762),
        maximum_height=_mm(cap_height, ISO_4762),
        drive="hex_socket",
        drive_size=_mm(cap_hex, ISO_4762),
        tool_clearance=_tool_clearance(counterbore_diameter, cap_height + 10.0),
    )
    # M3--M6 values were already controlled in the repository's source table.
    # Wider button-head values are useful policy defaults but have not yet been
    # transcribed from a controlled ISO table, so do not label them normative.
    button_source = ISO_7380_1 if 3.0 <= major <= 6.0 else LATTICE_POLICY
    button = HeadProfile(
        standard=button_source,
        style=HeadStyle.BUTTON,
        maximum_diameter=_mm(button_diameter, button_source),
        maximum_height=_mm(button_height, button_source),
        drive="hex_socket",
        drive_size=_mm(button_hex, button_source),
        tool_clearance=_tool_clearance(
            max(button_diameter + 0.5, button_hex + 2.0),
            button_height + 10.0,
        ),
    )
    recesses = (
        RecessProfile(
            style=RecessStyle.COUNTERBORE,
            applies_to_head_style=HeadStyle.SOCKET_CAP,
            diameter=_mm(counterbore_diameter, LATTICE_POLICY),
            depth=_mm(cap_height + 0.2, LATTICE_POLICY),
            included_angle_degrees=None,
            source=LATTICE_POLICY,
        ),
        RecessProfile(
            style=RecessStyle.COUNTERSINK,
            applies_to_head_style=HeadStyle.COUNTERSUNK,
            diameter=_mm(countersink_diameter, LATTICE_POLICY),
            depth=None,
            included_angle_degrees=90.0,
            source=LATTICE_POLICY,
        ),
    )
    return FastenerStandardRecord(
        schema_version="1.0.0",
        thread=thread,
        aliases=(nominal, f"{nominal}x{pitch_text}"),
        clearance=ClearanceProfile(
            close=_mm(close, ISO_273),
            normal=_mm(normal, ISO_273),
            loose=_mm(loose, ISO_273),
            source=ISO_273,
        ),
        tap_drill=TapDrillProfile(
            diameter=_mm(tap, LATTICE_POLICY),
            tool_designation=f"{tap:g} mm drill",
            target_thread_percent=None,
            source=LATTICE_POLICY,
        ),
        heads=(cap, button),
        recesses=recesses,
        engagement=EngagementPolicy(3.0, LATTICE_POLICY),
        sources=tuple(
            dict.fromkeys(
                (
                    ISO_261,
                    ISO_262,
                    ISO_273,
                    ISO_4762,
                    ISO_965_1,
                    button_source,
                    LATTICE_POLICY,
                )
            )
        ),
    )


_IMPERIAL_ROWS: Final = (
    # nominal, major in, tpi, series, close mm, normal mm, loose mm,
    # tap in, tap name, cap dia in, cap height in, hex in
    ("#4", 0.112, 40, "UNC", 3.0, 3.3, 3.6, 0.0890, "#43", 0.183, 0.112, 0.09375),
    ("#6", 0.138, 32, "UNC", 3.7, 4.0, 4.4, 0.1065, "#36", 0.226, 0.138, 0.109375),
    ("#8", 0.164, 32, "UNC", 4.4, 4.7, 5.1, 0.1360, "#29", 0.270, 0.164, 0.140625),
    ("#10", 0.190, 24, "UNC", 5.1, 5.4, 5.8, 0.1495, "#25", 0.312, 0.190, 0.15625),
    ("#10", 0.190, 32, "UNF", 5.1, 5.4, 5.8, 0.1590, "#21", 0.312, 0.190, 0.15625),
    ("1/4", 0.250, 20, "UNC", 6.8, 7.1, 7.5, 0.2010, "#7", 0.375, 0.250, 0.1875),
    ("1/4", 0.250, 28, "UNF", 6.8, 7.1, 7.5, 0.2130, "#3", 0.375, 0.250, 0.1875),
    ("5/16", 0.3125, 18, "UNC", 8.4, 8.8, 9.2, 0.2570, "F", 0.469, 0.312, 0.250),
    ("5/16", 0.3125, 24, "UNF", 8.4, 8.8, 9.2, 0.2720, "I", 0.469, 0.312, 0.250),
    ("3/8", 0.375, 16, "UNC", 10.0, 10.5, 11.0, 0.3125, "5/16 in", 0.562, 0.375, 0.3125),
    ("3/8", 0.375, 24, "UNF", 10.0, 10.5, 11.0, 0.3320, "Q", 0.562, 0.375, 0.3125),
)


def _imperial_record(row: tuple[object, ...]) -> FastenerStandardRecord:
    (
        nominal,
        major_in,
        tpi,
        series,
        close_mm,
        normal_mm,
        loose_mm,
        tap_in,
        tap_name,
        cap_diameter_in,
        cap_height_in,
        hex_in,
    ) = row
    nominal = str(nominal)
    series = str(series)
    tap_name = str(tap_name)
    tpi = int(tpi)
    canonical = f"{nominal}-{tpi} {series}"
    legacy_nominal = nominal.removeprefix("#")
    aliases = (
        canonical,
        f"{nominal}-{tpi}",
        f"{legacy_nominal}-{tpi}",
        f"{legacy_nominal}-{tpi} {series}",
    )
    major_in = float(major_in)
    cap_diameter_in = float(cap_diameter_in)
    cap_height_in = float(cap_height_in)
    hex_in = float(hex_in)
    thread = ThreadProfile(
        designation=canonical,
        nominal=nominal,
        system=ThreadSystem.UNIFIED_INCH,
        series=series,
        major_diameter=_inch(major_in, ASME_B1_1),
        pitch=_inch(1.0 / tpi, ASME_B1_1),
        threads_per_inch=tpi,
        source=ASME_B1_1,
        hand_source=ASME_B1_1,
        class_source=ASME_B1_1,
        default_hand=ThreadHand.RIGHT,
        allowed_hands=(ThreadHand.RIGHT, ThreadHand.LEFT),
        default_external_class="2A",
        default_internal_class="2B",
        allowed_external_classes=("1A", "2A", "3A"),
        allowed_internal_classes=("1B", "2B", "3B"),
    )
    head = HeadProfile(
        standard=LATTICE_POLICY,
        style=HeadStyle.SOCKET_CAP,
        maximum_diameter=_inch(cap_diameter_in, LATTICE_POLICY),
        maximum_height=_inch(cap_height_in, LATTICE_POLICY),
        drive="hex_socket",
        drive_size=_inch(hex_in, LATTICE_POLICY),
        tool_clearance=ToolClearanceProfile(
            access_diameter=_inch(cap_diameter_in + 0.025, LATTICE_POLICY),
            minimum_axial_clearance=_inch(cap_height_in + 0.4, LATTICE_POLICY),
            source=LATTICE_POLICY,
        ),
    )
    recesses = (
        RecessProfile(
            style=RecessStyle.COUNTERBORE,
            applies_to_head_style=HeadStyle.SOCKET_CAP,
            diameter=_inch(cap_diameter_in + 0.025, LATTICE_POLICY),
            depth=_inch(cap_height_in + 0.010, LATTICE_POLICY),
            included_angle_degrees=None,
            source=LATTICE_POLICY,
        ),
        RecessProfile(
            style=RecessStyle.COUNTERSINK,
            applies_to_head_style=HeadStyle.COUNTERSUNK,
            diameter=_inch(2.0 * major_in, LATTICE_POLICY),
            depth=None,
            included_angle_degrees=82.0,
            source=LATTICE_POLICY,
        ),
    )
    return FastenerStandardRecord(
        schema_version="1.0.0",
        thread=thread,
        aliases=aliases,
        clearance=ClearanceProfile(
            close=_mm(float(close_mm), LATTICE_POLICY),
            normal=_mm(float(normal_mm), LATTICE_POLICY),
            loose=_mm(float(loose_mm), LATTICE_POLICY),
            source=LATTICE_POLICY,
        ),
        tap_drill=TapDrillProfile(
            diameter=_inch(float(tap_in), LATTICE_POLICY),
            tool_designation=tap_name,
            target_thread_percent=None,
            source=LATTICE_POLICY,
        ),
        heads=(head,),
        recesses=recesses,
        engagement=EngagementPolicy(3.0, LATTICE_POLICY),
        sources=(ASME_B1_1, LATTICE_POLICY),
    )


_RECORDS = tuple(_metric_record(row) for row in _METRIC_ROWS) + tuple(
    _imperial_record(row) for row in _IMPERIAL_ROWS
)
FASTENER_STANDARDS = MappingProxyType(
    {record.thread.designation: record for record in _RECORDS}
)
METRIC_DESIGNATIONS: Final = tuple(
    record.thread.designation
    for record in _RECORDS
    if record.thread.system is ThreadSystem.ISO_METRIC
)
IMPERIAL_DESIGNATIONS: Final = tuple(
    record.thread.designation
    for record in _RECORDS
    if record.thread.system is ThreadSystem.UNIFIED_INCH
)


def _build_alias_index() -> MappingProxyType[str, str]:
    aliases: dict[str, str] = {}
    for record in _RECORDS:
        for alias in record.aliases:
            key = _normalize_designation(alias)
            existing = aliases.get(key)
            if existing is not None and existing != record.thread.designation:
                raise RuntimeError(
                    f"ambiguous catalog alias {alias!r}: {existing} and "
                    f"{record.thread.designation}"
                )
            aliases[key] = record.thread.designation
    return MappingProxyType(aliases)


_ALIASES = _build_alias_index()


def get_fastener_standard(designation: str) -> FastenerStandardRecord:
    """Resolve an exact semantic alias without snapping or substitution."""

    if not isinstance(designation, str) or not designation.strip():
        raise UnsupportedThreadError("thread designation must be a non-empty string")
    key = _normalize_designation(designation)
    try:
        canonical = _ALIASES[key]
    except KeyError as exc:
        raise UnsupportedThreadError(
            f"unsupported thread {designation!r}; no fastener was substituted"
        ) from exc
    return FASTENER_STANDARDS[canonical]


def resolve_thread(
    designation: str,
    *,
    hand: str | ThreadHand = ThreadHand.RIGHT,
    external_class: str | None = None,
    internal_class: str | None = None,
) -> ResolvedThread:
    record = get_fastener_standard(designation)
    parsed_hand = _parse_hand(hand)
    thread = record.thread
    if parsed_hand not in thread.allowed_hands:
        raise UnsupportedHandError(
            f"{parsed_hand.value} is unsupported for {thread.designation}"
        )
    selected_external = external_class or thread.default_external_class
    selected_internal = internal_class or thread.default_internal_class
    if selected_external not in thread.allowed_external_classes:
        allowed = ", ".join(thread.allowed_external_classes)
        raise UnsupportedThreadClassError(
            f"external class {selected_external!r} is unsupported for "
            f"{thread.designation}; supported: {allowed}"
        )
    if selected_internal not in thread.allowed_internal_classes:
        allowed = ", ".join(thread.allowed_internal_classes)
        raise UnsupportedThreadClassError(
            f"internal class {selected_internal!r} is unsupported for "
            f"{thread.designation}; supported: {allowed}"
        )
    return ResolvedThread(
        record=record,
        hand=parsed_hand,
        external_class=selected_external,
        internal_class=selected_internal,
    )


def get_clearance(
    designation: str,
    fit: str | ClearanceFit = ClearanceFit.NORMAL,
) -> NormalizedLength:
    return get_fastener_standard(designation).clearance.for_fit(fit)


def get_tap_drill(designation: str) -> TapDrillProfile:
    return get_fastener_standard(designation).tap_drill


def get_head(
    designation: str,
    *,
    standard: str | None = None,
    style: str | HeadStyle | None = None,
) -> HeadProfile:
    record = get_fastener_standard(designation)
    if (standard is None) == (style is None):
        raise AmbiguousDesignationError(
            "select exactly one of standard= or style= for a fastener head"
        )
    if standard is not None:
        return record.head_for_standard(standard)
    assert style is not None
    return record.head_for_style(style)


def get_recess(
    designation: str,
    style: str | RecessStyle,
) -> RecessProfile:
    return get_fastener_standard(designation).recess_for_style(style)


def get_tool_clearance(
    designation: str,
    *,
    standard: str | None = None,
    style: str | HeadStyle | None = None,
) -> ToolClearanceProfile:
    return get_head(designation, standard=standard, style=style).tool_clearance


__all__ = [
    "ASME_B1_1",
    "FASTENER_STANDARDS",
    "IMPERIAL_DESIGNATIONS",
    "ISO_261",
    "ISO_262",
    "ISO_273",
    "ISO_4762",
    "ISO_7380_1",
    "ISO_965_1",
    "LATTICE_POLICY",
    "METRIC_DESIGNATIONS",
    "AmbiguousDesignationError",
    "ClearanceFit",
    "ClearanceProfile",
    "DoubleNormalizationError",
    "EngagementPolicy",
    "FastenerStandardRecord",
    "FastenerStandardsError",
    "HeadProfile",
    "HeadStyle",
    "LengthUnit",
    "NormalizedLength",
    "RecessProfile",
    "RecessStyle",
    "ResolvedThread",
    "StandardBasis",
    "StandardRef",
    "TapDrillProfile",
    "ThreadHand",
    "ThreadProfile",
    "ThreadSystem",
    "ToolClearanceProfile",
    "UnitError",
    "UnsupportedFitError",
    "UnsupportedHandError",
    "UnsupportedHeadStyleError",
    "UnsupportedStandardError",
    "UnsupportedThreadClassError",
    "UnsupportedThreadError",
    "get_clearance",
    "get_fastener_standard",
    "get_head",
    "get_recess",
    "get_tap_drill",
    "get_tool_clearance",
    "normalize_length",
    "parse_clearance_fit",
    "parse_head_style",
    "parse_recess_style",
    "resolve_thread",
]
