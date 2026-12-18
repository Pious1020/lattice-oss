"""Recipe entry point for a gusseted structural corner mount."""

from __future__ import annotations

import cadquery as cq

from .structural_brackets import make_gusseted_corner_mount


def build(**parameters: object) -> cq.Workplane:
    """Build the recipe using metadata-provided parameters."""

    return make_gusseted_corner_mount(**parameters)


__all__ = ["build"]
