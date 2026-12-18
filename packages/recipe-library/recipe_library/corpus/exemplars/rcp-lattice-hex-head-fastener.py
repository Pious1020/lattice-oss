import cadquery as cq


def build(params):
    shank_diameter = float(params.get("shank_diameter_mm", 12.0))
    shank_length = float(params.get("shank_length_mm", 60.0))
    head_across_flats = float(params.get("head_across_flats_mm", 18.0))
    head_height = float(params.get("head_height_mm", 8.0))
    head = cq.Workplane("XY").polygon(6, head_across_flats).extrude(head_height)
    shank = (
        cq.Workplane("XY")
        .workplane(offset=head_height)
        .circle(shank_diameter / 2.0)
        .extrude(shank_length)
    )
    return head.union(shank)
