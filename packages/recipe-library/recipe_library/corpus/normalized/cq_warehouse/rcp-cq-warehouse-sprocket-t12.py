import cadquery as cq


def build(params):
    bore_diameter = float(params.get("bore_diameter_mm", 6.0))
    chain_pitch = float(params.get("chain_pitch_mm", 12.7))
    thickness = float(params.get("thickness_mm", 5.0))
    tooth_count = int(params.get("tooth_count", 12))
    root_radius = chain_pitch * tooth_count * 0.44
    tooth_length = chain_pitch * 1.8
    tooth_width = chain_pitch * 1.2
    result = cq.Workplane("XY").circle(root_radius).circle(bore_diameter / 2.0).extrude(thickness)
    for index in range(tooth_count):
        angle = 360.0 * index / tooth_count
        tooth = cq.Workplane("XY").box(tooth_length, tooth_width, thickness).translate((root_radius, 0.0, thickness / 2.0)).rotate((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), angle)
        result = result.union(tooth)
    return result
