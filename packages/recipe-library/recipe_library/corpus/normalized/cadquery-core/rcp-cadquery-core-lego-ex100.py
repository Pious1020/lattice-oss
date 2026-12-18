import cadquery as cq


def build(params):
    height = float(params.get("height_mm", 9.6))
    length = float(params.get("length_mm", 31.8))
    stud_diameter = float(params.get("stud_diameter_mm", 4.8))
    stud_height = float(params.get("stud_height_mm", 1.8))
    width = float(params.get("width_mm", 15.8))
    result = cq.Workplane("XY").box(length, width, height)
    x_step = length / 4.0
    y_step = width / 2.0
    for x_index in range(4):
        for y_index in range(2):
            stud = cq.Workplane("XY").workplane(offset=height / 2.0).center(-length / 2.0 + x_step * (x_index + 0.5), -width / 2.0 + y_step * (y_index + 0.5)).circle(stud_diameter / 2.0).extrude(stud_height)
            result = result.union(stud)
    return result
