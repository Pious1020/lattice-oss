"""Test fixture: 30x30x15 open box with 0.8mm walls and 3mm floor."""
import cadquery as cq


def build(params):
    """Return a thin-walled open box.

    Outer: 30 x 30 x 15 mm
    Wall thickness: 0.8 mm
    Floor thickness: 3.0 mm
    Open top (no lid).
    """
    wall = params.get("wall_mm", 0.8)
    floor_t = params.get("floor_mm", 3.0)
    outer_x = params.get("outer_x_mm", 30.0)
    outer_y = params.get("outer_y_mm", 30.0)
    outer_z = params.get("outer_z_mm", 15.0)

    inner_x = outer_x - 2 * wall
    inner_y = outer_y - 2 * wall
    inner_z = outer_z - floor_t  # hollow from top down to floor

    box = cq.Workplane("XY").box(outer_x, outer_y, outer_z, centered=(True, True, False))
    pocket = (
        cq.Workplane("XY")
        .workplane(offset=floor_t)
        .box(inner_x, inner_y, inner_z, centered=(True, True, False))
    )
    return box.cut(pocket)
