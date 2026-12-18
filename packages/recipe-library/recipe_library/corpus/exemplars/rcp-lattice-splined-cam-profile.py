import cadquery as cq


def build(params):
    base_radius = float(params.get("base_radius_mm", 20.0))
    nose_radius = float(params.get("nose_radius_mm", 34.0))
    thickness = float(params.get("thickness_mm", 12.0))

    # SPLINE DRAWS A CURVE THROUGH POINTS, which is how a cam flank, an aerofoil or any
    # blended profile is expressed. Every recipe in the normalized corpus draws with
    # circles and lines only, so a curved profile could only be approximated as something
    # it is not.
    #
    # The points are a plain list of (x, y) tuples: base circle, rising flank, nose, and
    # back down. `close()` joins the last point to the first before the extrude.
    flank = [
        (base_radius, 0.0),
        (base_radius * 0.95, base_radius * 0.55),
        (nose_radius * 0.55, nose_radius * 0.80),
        (0.0, nose_radius),
        (-nose_radius * 0.55, nose_radius * 0.80),
        (-base_radius * 0.95, base_radius * 0.55),
        (-base_radius, 0.0),
    ]
    return (
        cq.Workplane("XY")
        .moveTo(base_radius, 0.0)
        .spline(flank)
        .lineTo(base_radius, 0.0)
        .close()
        .extrude(thickness)
    )
