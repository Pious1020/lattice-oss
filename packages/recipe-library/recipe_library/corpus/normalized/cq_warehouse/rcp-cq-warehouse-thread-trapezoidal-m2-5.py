import cadquery as cq


def build(params):
    length = float(params.get("length_mm", 10.0))
    major_diameter = float(params.get("major_diameter_mm", 2.5))
    pitch = float(params.get("pitch_mm", 0.45))
    thread_depth = float(params.get("thread_depth_mm", 0.2475))
    minor_radius = major_diameter / 2.0 - thread_depth
    result = cq.Workplane("XY").circle(minor_radius).extrude(length)
    turn_count = int(length / pitch)
    crest_height = min(pitch * 0.35, thread_depth)
    for index in range(turn_count + 1):
        crest = cq.Workplane("XY").workplane(offset=index * pitch).circle(major_diameter / 2.0).circle(minor_radius).extrude(crest_height)
        result = result.union(crest)
    return result
