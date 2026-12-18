import cadquery as cq


def build(params):
    bore_diameter = float(params.get("bore_diameter_mm", 8.0))
    height = float(params.get("height_mm", 16.8))
    length = float(params.get("length_mm", 70.0))
    width = float(params.get("width_mm", 42.0))
    block = cq.Workplane("XY").box(length, width, height)
    return block.faces(">Z").workplane().hole(bore_diameter)
