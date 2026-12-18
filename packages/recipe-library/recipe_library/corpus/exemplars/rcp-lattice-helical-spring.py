import cadquery as cq


def build(params):
    mean_diameter = float(params.get("mean_diameter_mm", 24.0))
    wire_diameter = float(params.get("wire_diameter_mm", 3.0))
    free_length = float(params.get("free_length_mm", 50.0))
    coils = float(params.get("coils", 6.0))
    pitch = free_length / coils
    helix = cq.Wire.makeHelix(
        pitch=pitch, height=free_length, radius=mean_diameter / 2.0
    )
    return (
        cq.Workplane("XY")
        .center(mean_diameter / 2.0, 0.0)
        .circle(wire_diameter / 2.0)
        .sweep(cq.Workplane(helix), isFrenet=True)
    )
