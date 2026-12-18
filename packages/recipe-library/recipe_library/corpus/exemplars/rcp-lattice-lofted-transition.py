import cadquery as cq


def build(params):
    height = float(params.get("height_mm", 90.0))
    base = float(params.get("base_width_mm", 80.0))
    top_diameter = float(params.get("top_diameter_mm", 40.0))
    return (
        cq.Workplane("XY")
        .rect(base, base)
        .workplane(offset=height)
        .circle(top_diameter / 2.0)
        .loft(combine=True)
    )
