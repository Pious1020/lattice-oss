import cadquery as cq


def build(params):
    bore_diameter = float(params.get("bore_diameter_mm", 17.0))
    outer_diameter = float(params.get("outer_diameter_mm", 44.2))
    race_gap = float(params.get("race_gap_mm", 3.06))
    width = float(params.get("width_mm", 13.6))
    middle_radius = (outer_diameter + bore_diameter) / 4.0
    outer_race = cq.Workplane("XY").circle(outer_diameter / 2.0).circle(middle_radius + race_gap / 2.0).extrude(width)
    inner_race = cq.Workplane("XY").circle(middle_radius - race_gap / 2.0).circle(bore_diameter / 2.0).extrude(width)
    return outer_race.union(inner_race)
