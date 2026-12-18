import cadquery as cq


def build(params):
    hole_diameter = float(params.get("hole_diameter_mm", 4.0))
    hole_spacing = float(params.get("hole_spacing_mm", 18.56))
    length = float(params.get("length_mm", 69.6))
    thickness = float(params.get("thickness_mm", 4.0))
    width = float(params.get("width_mm", 46.4))
    plate = cq.Workplane("XY").box(length, width, thickness)
    points = [(-hole_spacing, 0.0), (hole_spacing, 0.0)]
    return plate.faces(">Z").workplane().pushPoints(points).hole(hole_diameter)
