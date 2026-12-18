import cadquery as cq


def build(params):
    length = float(params.get("length_mm", 80.0))
    width = float(params.get("width_mm", 60.0))
    height = float(params.get("height_mm", 40.0))
    wall = float(params.get("wall_thickness_mm", 2.5))

    # SHELL HOLLOWS A SOLID BY ITS WALL, which no recipe in the normalized corpus shows.
    # The face selector names which face is removed to open the cavity; a negative
    # thickness shells inward, so the outer envelope stays exactly as dimensioned.
    return (
        cq.Workplane("XY")
        .box(length, width, height)
        .faces(">Z")
        .shell(-wall)
    )
