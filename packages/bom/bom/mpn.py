"""McMaster part number mapping and BOM enrichment for fasteners."""

from __future__ import annotations

from typing import Sequence
from design_state.models import BOMItem, Component, Entity, FastenerSpec

# MCMASTER: dict[(standard, thread, length_mm, head)] -> MPN
# Common grid: ISO 7380 button M2.5/M3/M4 x 6/8/10/12
# and ISO 4762 cap M3/M4/M5 x 8/10/12/16.
# If unsure, use None and note "lookup needed".
MCMASTER: dict[tuple[str, str, float, str], str | None] = {
    # ISO 7380 button head screws
    # M2.5: lookup needed
    ("ISO 7380", "M2.5", 6.0, "button"): None,  # lookup needed
    ("ISO 7380", "M2.5", 8.0, "button"): None,  # lookup needed
    ("ISO 7380", "M2.5", 10.0, "button"): None,  # lookup needed
    ("ISO 7380", "M2.5", 12.0, "button"): None,  # lookup needed

    # M3 button
    ("ISO 7380", "M3", 6.0, "button"): "92095A179",
    ("ISO 7380", "M3", 8.0, "button"): "92095A181",
    ("ISO 7380", "M3", 10.0, "button"): "92095A182",
    ("ISO 7380", "M3", 12.0, "button"): "92095A183",

    # M4 button
    ("ISO 7380", "M4", 6.0, "button"): "92095A188",
    ("ISO 7380", "M4", 8.0, "button"): "92095A189",
    ("ISO 7380", "M4", 10.0, "button"): "92095A190",
    ("ISO 7380", "M4", 12.0, "button"): "92095A192",

    # ISO 4762 cap head screws
    # M3 cap
    ("ISO 4762", "M3", 8.0, "cap"): "91290A113",
    ("ISO 4762", "M3", 10.0, "cap"): "91290A115",
    ("ISO 4762", "M3", 12.0, "cap"): "91290A117",
    ("ISO 4762", "M3", 16.0, "cap"): "91290A120",

    # M4 cap
    ("ISO 4762", "M4", 8.0, "cap"): "91290A140",
    ("ISO 4762", "M4", 10.0, "cap"): "91290A144",
    ("ISO 4762", "M4", 12.0, "cap"): "91290A148",
    ("ISO 4762", "M4", 16.0, "cap"): "91290A154",

    # M5 cap
    ("ISO 4762", "M5", 8.0, "cap"): "91290A222",
    ("ISO 4762", "M5", 10.0, "cap"): "91290A224",
    ("ISO 4762", "M5", 12.0, "cap"): "91290A225",
    ("ISO 4762", "M5", 16.0, "cap"): "91290A226",
}


def mpn_for(fastener: FastenerSpec) -> str | None:
    """Return the McMaster Part Number (MPN) for a given FastenerSpec, or None."""
    key = (fastener.standard, fastener.thread, float(fastener.length_mm), fastener.head)
    return MCMASTER.get(key)


def enrich_bom(bom_items: list[BOMItem], entities: Sequence[Entity]) -> list[BOMItem]:
    """Enrich BOM items with MPN filled from entities where known. Fills only empty MPNs."""
    # Create lookup for components
    components = {e.id: e for e in entities if isinstance(e, Component)}

    for item in bom_items:
        # Fills only empty MPNs
        if item.mpn:
            continue

        cids = [cid.strip() for cid in item.component.split(",")]
        resolved_mpn = None

        for cid in cids:
            comp = components.get(cid)
            if comp is None:
                continue

            if comp.kind == "fastener" and comp.fastener:
                resolved_mpn = mpn_for(comp.fastener)
                if resolved_mpn:
                    break

            # Fallback to source MPN if present
            source_mpn = comp.source.get("mpn")
            if source_mpn:
                resolved_mpn = source_mpn
                break

        if resolved_mpn:
            item.mpn = resolved_mpn
            # Optionally set vendor to McMaster-Carr if we matched a McMaster part
            if resolved_mpn.startswith("9") and not item.vendor:
                item.vendor = "McMaster-Carr"

    return bom_items
