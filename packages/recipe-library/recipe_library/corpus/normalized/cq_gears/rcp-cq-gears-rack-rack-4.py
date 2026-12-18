import cadquery as cq


def build(params):
    length = float(params.get("length_mm", 140.0))
    module = float(params.get("module_mm", 1.75))
    thickness = float(params.get("thickness_mm", 6.0))
    tooth_count = int(params.get("tooth_count", 36))
    result = cq.Workplane("XY").box(length, module * 3.0, thickness)
    spacing = length / tooth_count
    for index in range(tooth_count):
        tooth = cq.Workplane("XY").box(spacing * 0.65, module * 1.5, thickness).translate((-length / 2.0 + spacing * (index + 0.5), module * 2.0, 0.0))
        result = result.union(tooth)
    return result
