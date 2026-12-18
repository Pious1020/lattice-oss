"""Recipe entry point for a hexagonal PCB standoff."""

from __future__ import annotations

import cadquery as cq

from .pcb_standoffs import make_hex_pcb_standoff


def build(**parameters: object) -> cq.Workplane:
    """Build the recipe using metadata-provided parameters."""

    return make_hex_pcb_standoff(**parameters)


__all__ = ["build"]
