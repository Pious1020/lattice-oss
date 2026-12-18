"""Recipe entry point for a planar structural T-joint."""

from __future__ import annotations

import cadquery as cq

from .structural_brackets import make_t_joint


def build(**parameters: object) -> cq.Workplane:
    """Build the recipe using metadata-provided parameters."""

    return make_t_joint(**parameters)


__all__ = ["build"]
