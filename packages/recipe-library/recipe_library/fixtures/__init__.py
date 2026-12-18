"""Parametric mechanical fixture recipes and shared hardware standards.

Recipe modules remain lazily imported so package discovery does not require a
CadQuery runtime until a concrete part is built.  JSON sidecars beside each
module provide the searchable recipe metadata.
"""

from __future__ import annotations

from .legacy import BOX_SOURCE, PLATE_SOURCE, hand_authored_fixtures


__all__ = ["BOX_SOURCE", "PLATE_SOURCE", "hand_authored_fixtures"]
