import cadquery as cq
import math


def build(params):
    across_flats = float(params.get("across_flats_mm", 10.0))
    head_height = float(params.get("head_height_mm", 4.0))
    shank_diameter = float(params.get("shank_diameter_mm", 6.0))
    shank_length = float(params.get("shank_length_mm", 25.0))
    thread_pitch = float(params.get("thread_pitch_mm", 1.0))
    thread_depth = float(params.get("thread_depth_mm", 0.6))
    washer_face_diameter = float(params.get("washer_face_diameter_mm", 11.0))

    # HEX HEAD, WITH ACTUAL FLATS. `polygon` takes the across-CORNERS circumscribed
    # diameter, so a hex specified across the flats must be converted:
    # corners = flats / cos(30 degrees). Drawing a hex head with `circle` is how every
    # bolt in this corpus came out round.
    across_corners = across_flats / math.cos(math.radians(30.0))
    head = cq.Workplane("XY").polygon(6, across_corners).extrude(head_height)

    # The washer face the head seats on. Kept at or above the 1 mm CNC minimum wall:
    # an earlier 0.8 taught the author to extrude a 0.5 mm flange, which
    # design-intent-cnc-min-wall then refused three times in a row.
    washer_face_height = max(float(params.get("washer_face_height_mm", 1.2)), 1.0)
    washer_face = (
        cq.Workplane("XY")
        .circle(washer_face_diameter / 2.0)
        .extrude(washer_face_height)
    )

    # THE THREAD. A helical path swept with a section is what makes a thread a thread; a
    # cylinder with a diameter is only a shank.
    #
    # Square section, not a 60-degree vee. A triangular profile self-intersects on a tight
    # helix and the sweep collapses -- measured: 22 solids in a 0.3 mm box. A rectangle
    # sweeps cleanly and is a real thread form (square/Acme family). Say which form it is
    # rather than implying an ISO profile that is not there.
    #
    # The path is passed POSITIONALLY as cq.Workplane(helix). The untrusted policy denies
    # `.add()` -- "CadQuery add is not permitted in untrusted recipes" -- and denies
    # cq.Workplane(obj=...) as a pass-through slot. The positional form is what
    # rcp-lattice-helical-spring already uses and is permitted.
    mean_radius = shank_diameter / 2.0 - thread_depth / 2.0
    helix = cq.Wire.makeHelix(
        pitch=thread_pitch, height=shank_length, radius=mean_radius
    )
    crest = (
        cq.Workplane("XY")
        .center(mean_radius, 0.0)
        .rect(thread_depth, thread_pitch * 0.6)
        .sweep(cq.Workplane(helix), isFrenet=True)
        .translate((0.0, 0.0, -shank_length))
    )

    root = (
        cq.Workplane("XY")
        .workplane(offset=-shank_length)
        .circle(mean_radius)
        .extrude(shank_length)
    )

    return head.union(washer_face).union(root).union(crest)
