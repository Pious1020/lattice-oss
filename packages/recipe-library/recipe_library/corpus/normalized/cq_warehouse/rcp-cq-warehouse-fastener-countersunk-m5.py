import cadquery as cq


def build(params):
    head_diameter = float(params.get("head_diameter_mm", 10.0))
    head_height = float(params.get("head_height_mm", 2.75))
    length = float(params.get("length_mm", 20.0))
    shank_diameter = float(params.get("shank_diameter_mm", 5.0))
    shank = cq.Workplane("XY").circle(shank_diameter / 2.0).extrude(length)
    head = cq.Workplane("XY").workplane(offset=length).circle(head_diameter / 2.0).extrude(head_height)
    return shank.union(head)
