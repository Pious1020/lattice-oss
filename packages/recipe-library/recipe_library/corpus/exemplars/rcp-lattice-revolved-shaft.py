import cadquery as cq


def build(params):
    length = float(params.get("length_mm", 180.0))
    major = float(params.get("major_diameter_mm", 40.0))
    minor = float(params.get("minor_diameter_mm", 25.0))
    shoulder = float(params.get("shoulder_mm", 40.0))
    profile = [
        (0.0, 0.0),
        (major / 2.0, 0.0),
        (major / 2.0, shoulder),
        (minor / 2.0, shoulder),
        (minor / 2.0, length),
        (0.0, length),
        (0.0, 0.0),
    ]
    return (
        cq.Workplane("XZ")
        .polyline(profile)
        .close()
        .revolve(360.0, (0.0, 0.0, 0.0), (0.0, 1.0, 0.0))
    )
