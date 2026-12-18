import cadquery as cq


def build(params):
    bore_diameter = float(params.get("bore_diameter_mm", 8.0))
    height = float(params.get("height_mm", 12.96))
    length = float(params.get("length_mm", 54.0))
    width = float(params.get("width_mm", 32.4))
    block = cq.Workplane("XY").box(length, width, height)
    return block.faces(">Z").workplane().hole(bore_diameter)
