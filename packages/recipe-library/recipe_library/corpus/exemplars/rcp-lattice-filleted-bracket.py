import cadquery as cq


def build(params):
    length = float(params.get("length_mm", 120.0))
    width = float(params.get("width_mm", 80.0))
    thickness = float(params.get("thickness_mm", 12.0))
    fillet_radius = float(params.get("fillet_radius_mm", 10.0))
    hole_diameter = float(params.get("hole_diameter_mm", 9.0))
    return (
        cq.Workplane("XY")
        .box(length, width, thickness)
        .edges("|Z")
        .fillet(fillet_radius)
        .faces(">Z")
        .workplane()
        .pushPoints([(-length / 3.0, 0.0), (length / 3.0, 0.0)])
        .hole(hole_diameter)
    )
