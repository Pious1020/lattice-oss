import cadquery as cq


def build(params):
    return cq.Workplane("XY").box(0, 40, 4)  # zero dimension -> kernel error
