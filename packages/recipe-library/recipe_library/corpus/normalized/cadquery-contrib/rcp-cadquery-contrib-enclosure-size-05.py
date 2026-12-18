import cadquery as cq


def build(params):
    height = float(params.get("height_mm", 40.25))
    length = float(params.get("length_mm", 138.0))
    wall = float(params.get("wall_mm", 2.0))
    width = float(params.get("width_mm", 92.0))
    outer = cq.Workplane("XY").box(width, length, height)
    inner = cq.Workplane("XY").box(width - 2.0 * wall, length - 2.0 * wall, height).translate((0.0, 0.0, wall))
    return outer.cut(inner)
