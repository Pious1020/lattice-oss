"""Test fixture: axis-aligned box for interference probing."""
import cadquery as cq


def build(params):
    sx = params.get("sx_mm", 10.0)
    sy = params.get("sy_mm", 10.0)
    sz = params.get("sz_mm", 10.0)
    return cq.Workplane("XY").box(sx, sy, sz, centered=(True, True, True))
