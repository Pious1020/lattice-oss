import cadquery as cq


def build(params):
    length = float(params.get("length_mm", 200.0))
    width = float(params.get("width_mm", 150.0))
    height = float(params.get("height_mm", 120.0))
    wall = float(params.get("wall_mm", 8.0))
    outer = cq.Workplane("XY").box(length, width, height)
    cavity = cq.Workplane("XY").box(
        length - 2.0 * wall, width - 2.0 * wall, height - 2.0 * wall
    )
    return outer.cut(cavity)
