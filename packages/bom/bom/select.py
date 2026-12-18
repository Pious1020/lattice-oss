"""Deterministic fastener selection over the immutable standards catalog."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from bom.fasteners import WASHERS, JointStack, select_screw_length
from bom.standards import (
    LATTICE_POLICY,
    HeadProfile,
    HeadStyle,
    NormalizedLength,
    ResolvedThread,
    ThreadHand,
    ThreadSystem,
    UnsupportedHeadStyleError,
    UnsupportedStandardError,
    UnsupportedThreadError,
    get_head,
    normalize_length,
    parse_head_style,
    resolve_thread,
)


class SelectionStatus(str, Enum):
    SELECTED = "selected"
    NO_STANDARD_LENGTH = "no_standard_length"


@dataclass(frozen=True, slots=True)
class FastenerSelection:
    thread: ResolvedThread
    length: NormalizedLength
    head: HeadProfile
    with_washer: bool
    washer_thickness: NormalizedLength | None

    def to_legacy_dict(self) -> dict[str, Any]:
        """Return the historical dictionary shape plus explicit provenance."""

        thread = self.thread.record.thread
        source_refs = tuple(
            dict.fromkeys(
                (
                    thread.source,
                    thread.hand_source,
                    thread.class_source,
                    self.head.standard,
                    self.thread.record.engagement.source,
                    self.length.source,
                )
            )
        )
        return {
            "thread": thread.designation,
            "length_mm": self.length.mm,
            "standard": self.head.standard.designation,
            "standard_edition": self.head.standard.edition,
            "head": self.head.style.value,
            "head_dia_mm": self.head.maximum_diameter.mm,
            "head_h_mm": self.head.maximum_height.mm,
            "drive": self.head.drive,
            "drive_size_mm": self.head.drive_size.mm,
            "thread_pitch_mm": thread.pitch.mm,
            "thread_series": thread.series,
            "hand": self.thread.hand.value,
            "external_class": self.thread.external_class,
            "internal_class": self.thread.internal_class,
            "washer": self.with_washer,
            "nut_or_insert_hint": None,
            "source_standards": tuple(
                f"{source.designation}:{source.edition}" for source in source_refs
            ),
        }


@dataclass(frozen=True, slots=True)
class FastenerSelectionResult:
    status: SelectionStatus
    selection: FastenerSelection | None
    reason: str | None


def select_fastener_result(
    stack: JointStack,
    thread: str,
    head: str | HeadStyle = HeadStyle.BUTTON,
    with_washer: bool = False,
    *,
    standard: str | None = None,
    hand: str | ThreadHand = ThreadHand.RIGHT,
    external_class: str | None = None,
    internal_class: str | None = None,
) -> FastenerSelectionResult:
    """Select a metric fastener or return a typed no-length outcome.

    Unsupported thread, class, hand, head style, or product standard inputs
    raise typed catalog errors.  They are never converted or silently replaced.
    """

    resolved = resolve_thread(
        thread,
        hand=hand,
        external_class=external_class,
        internal_class=internal_class,
    )
    if resolved.record.thread.system is not ThreadSystem.ISO_METRIC:
        raise UnsupportedThreadError(
            f"{thread!r} is not metric; use the unified-inch length selector"
        )

    parsed_head = parse_head_style(head)
    if standard is None:
        head_profile = get_head(thread, style=parsed_head)
    else:
        head_profile = get_head(thread, standard=standard)
        if head_profile.style is not parsed_head:
            raise UnsupportedHeadStyleError(
                f"standard {standard!r} provides {head_profile.style.value!r}, "
                f"not requested style {parsed_head.value!r}"
            )

    layers = list(stack.layers_mm)
    washer_thickness: NormalizedLength | None = None
    if with_washer:
        washer_dims = WASHERS.get(resolved.record.thread.designation)
        if washer_dims is None:
            raise UnsupportedStandardError(
                f"no controlled washer is available for {resolved.designation}"
            )
        washer_thickness = normalize_length(
            washer_dims[1],
            "mm",
            source=LATTICE_POLICY,
        )
        layers.append(washer_thickness.mm)

    modified_stack = JointStack(
        layers_mm=tuple(layers),
        thread_engagement_target_mm=stack.thread_engagement_target_mm,
    )
    length_mm = select_screw_length(modified_stack, resolved.designation)
    if length_mm is None:
        return FastenerSelectionResult(
            status=SelectionStatus.NO_STANDARD_LENGTH,
            selection=None,
            reason=(
                f"no standard metric length fits {resolved.designation} with "
                f"{modified_stack.grip_mm:g} mm grip"
            ),
        )

    selection = FastenerSelection(
        thread=resolved,
        length=normalize_length(length_mm, "mm", source=LATTICE_POLICY),
        head=head_profile,
        with_washer=with_washer,
        washer_thickness=washer_thickness,
    )
    return FastenerSelectionResult(
        status=SelectionStatus.SELECTED,
        selection=selection,
        reason=None,
    )


def select_fastener(
    stack: JointStack,
    thread: str,
    head: str = "button",
    with_washer: bool = False,
    *,
    standard: str | None = None,
    hand: str | ThreadHand = ThreadHand.RIGHT,
    external_class: str | None = None,
    internal_class: str | None = None,
) -> dict[str, Any] | None:
    """Compatibility wrapper returning ``None`` only for no fitting length."""

    result = select_fastener_result(
        stack,
        thread,
        head,
        with_washer,
        standard=standard,
        hand=hand,
        external_class=external_class,
        internal_class=internal_class,
    )
    if result.selection is None:
        return None
    return result.selection.to_legacy_dict()


def convert_thread(
    callout: dict[str, Any],
    to_thread: str,
    stack: JointStack,
) -> dict[str, Any] | None:
    """Convert only after the caller explicitly names the destination thread."""

    return select_fastener(
        stack=stack,
        thread=to_thread,
        head=callout["head"],
        with_washer=callout["washer"],
        hand=callout.get("hand", ThreadHand.RIGHT),
        external_class=callout.get("external_class"),
        internal_class=callout.get("internal_class"),
    )


__all__ = [
    "FastenerSelection",
    "FastenerSelectionResult",
    "SelectionStatus",
    "convert_thread",
    "select_fastener",
    "select_fastener_result",
]
