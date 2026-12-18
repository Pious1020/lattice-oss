import cadquery as cq


def build(params):
    height = float(params.get("height_mm", 50.0))
    thickness = float(params.get("thickness_mm", 5.0))
    width = float(params.get("width_mm", 18.0))
    spine = cq.Workplane("XY").box(thickness, width, height)
    arm = cq.Workplane("XY").box(width, width, thickness).translate((width / 2.0, 0.0, height / 2.0 - thickness / 2.0))
    return spine.union(arm)
