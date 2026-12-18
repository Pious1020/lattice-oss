"""Recipe entry point for a DIN-35 mounting adapter."""

from __future__ import annotations

import cadquery as cq

from .din_rail import make_din35_rail_adapter


def build(**parameters: object) -> cq.Workplane:
    """Build the recipe using metadata-provided parameters."""

    return make_din35_rail_adapter(**parameters)


__all__ = ["build"]
