"""Test fixture: 40x40x4 plate with a 2.7mm hole at each of 4 corners (30mm square pattern)."""
import cadquery as cq


def build(params):
    t = params.get("thickness_mm", 4.0)
    return (
        cq.Workplane("XY")
        .box(40, 40, t, centered=(True, True, False))
        .faces(">Z").workplane()
        .rect(30, 30, forConstruction=True).vertices()
        .hole(params.get("hole_dia_mm", 2.7))
    )
