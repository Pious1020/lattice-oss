"""Recipe entry point for a flat structural L bracket."""

from __future__ import annotations

import cadquery as cq

from .structural_brackets import make_flat_l_bracket


def build(**parameters: object) -> cq.Workplane:
    """Build the recipe using metadata-provided parameters."""

    return make_flat_l_bracket(**parameters)


__all__ = ["build"]
