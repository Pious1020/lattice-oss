"""Cost estimation logic for BOM items, assemblies, and 3D printed parts."""

from __future__ import annotations

import re
from typing import Any

from design_state import BOMItem, Entity


FASTENER_UNIT_USD: dict[str, float] = {
    "M2": 0.06,
    "M2.5": 0.08,
    "M3": 0.07,
    "M4": 0.09,
    "M5": 0.12,
    "M6": 0.15,
}


def estimate_item_cost(item: BOMItem, entities: dict[str, Entity] | list[Entity]) -> float | None:
    """Estimate the unit cost in USD of a BOM item.

    Looks up fastener specs, inserts, t-nuts, or printed parts to estimate costs.
    """
    if getattr(item, "unit_cost_usd", None) is not None:
        return item.unit_cost_usd

    # Resolve component from entities
    comp = None
    if isinstance(entities, dict):
        comp = entities.get(item.component)
    elif isinstance(entities, list):
        comp = next((e for e in entities if getattr(e, "id", None) == item.component), None)

    # Check for insert or t-nut first (highest precedence or specific override)
    desc = (item.description or "").lower()
    notes = (item.notes or "").lower()
    comp_name = (getattr(comp, "name", "") or "").lower() if comp else ""
    mpn = (getattr(item, "mpn", "") or "").lower() if item else ""

    # Check for insert
    if "insert" in desc or "insert" in notes or "insert" in comp_name or "insert" in mpn:
        return 0.18

    # Check for t-nut
    if any(k in desc or k in notes or k in comp_name or k in mpn for k in ["t-nut", "t nut", "t_nut", "tnut"]):
        return 0.25

    # Check fastener specs if the component is a fastener
    if comp and getattr(comp, "fastener", None) is not None:
        fastener = comp.fastener
        thread = fastener.thread.strip()
        if thread in FASTENER_UNIT_USD:
            return FASTENER_UNIT_USD[thread]
        # Fallback to substring matching if thread is e.g. "M3x10" or similar
        for t, cost in FASTENER_UNIT_USD.items():
            if t in thread:
                return cost

    # Check print items
    if item.source_kind == "print":
        mass_g = None
        if comp and getattr(comp, "mass_g", None) is not None:
            mass_g = comp.mass_g
        elif comp and getattr(comp, "geometry", None) is not None and comp.geometry.bbox_mm is not None:
            bbox = comp.geometry.bbox_mm
            volume_mm3 = bbox[0] * bbox[1] * bbox[2]
            mat = getattr(comp, "material", "PETG") or "PETG"
            est = print_estimate(volume_mm3, material=mat)
            mass_g = est["mass_g"]

        if mass_g is not None:
            return mass_g * 0.025

    # Fallback to matching standard thread names in description/name
    for thread_name, cost in FASTENER_UNIT_USD.items():
        pattern = r"\b" + re.escape(thread_name) + r"\b"
        if re.search(pattern, desc) or re.search(pattern, comp_name):
            return cost

    return None


def estimate_bom(
    bom_items: list[BOMItem], entities: dict[str, Entity] | list[Entity]
) -> dict[str, Any]:
    """Estimate the cost of a list of BOM items."""
    lines = []
    total_usd = 0.0
    for item in bom_items:
        unit_usd = estimate_item_cost(item, entities)
        if unit_usd is not None:
            ext_usd = unit_usd * item.qty
            total_usd += ext_usd
        else:
            ext_usd = None
        lines.append({
            "id": item.id,
            "unit_usd": unit_usd,
            "ext_usd": ext_usd,
        })
    return {
        "lines": lines,
        "total_usd": total_usd,
    }


def print_estimate(volume_mm3: float, material: str = "PETG") -> dict[str, float]:
    """Calculate the estimated 3D print mass, material cost, and rough print time.

    Densities:
    - PETG: 1.27 g/cm3
    - PLA: 1.24 g/cm3
    Material cost: $0.025 / g
    Print rate: 30 cm3 / h
    """
    material_upper = material.upper()
    if "PLA" in material_upper:
        density = 1.24
    else:
        density = 1.27  # Default to PETG density

    volume_cm3 = volume_mm3 / 1000.0
    mass_g = volume_cm3 * density
    material_usd = mass_g * 0.025
    time_h_rough = volume_cm3 / 30.0

    return {
        "mass_g": mass_g,
        "material_usd": material_usd,
        "time_h_rough": time_h_rough,
    }
