import cadquery as cq


def build(params):
    height = float(params.get("height_mm", 58.0))
    inner_diameter = float(params.get("inner_diameter_mm", 23.2))
    wall = float(params.get("wall_mm", 2.0))
    outer_diameter = inner_diameter + 2.0 * wall
    return cq.Workplane("XY").circle(outer_diameter / 2.0).circle(inner_diameter / 2.0).extrude(height)
