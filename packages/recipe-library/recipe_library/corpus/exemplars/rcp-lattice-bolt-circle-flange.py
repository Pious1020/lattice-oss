import cadquery as cq


def build(params):
    outer_diameter = float(params.get("outer_diameter_mm", 160.0))
    bore_diameter = float(params.get("bore_diameter_mm", 60.0))
    thickness = float(params.get("thickness_mm", 14.0))
    bolt_circle_diameter = float(params.get("bolt_circle_diameter_mm", 120.0))
    bolt_diameter = float(params.get("bolt_diameter_mm", 11.0))
    bolt_count = int(params.get("bolt_count", 8))
    flange = (
        cq.Workplane("XY")
        .circle(outer_diameter / 2.0)
        .circle(bore_diameter / 2.0)
        .extrude(thickness)
    )
    return (
        flange.faces(">Z")
        .workplane()
        .polarArray(bolt_circle_diameter / 2.0, 0.0, 360.0, bolt_count)
        .hole(bolt_diameter)
    )
