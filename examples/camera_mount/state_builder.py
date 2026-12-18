"""Design state for the camera mount example (assembly-first, state = truth).

Would normally be produced by the Requirements/Layout agents; here it is
authored deterministically as the reference example for the v0 pipeline.
"""

from bom import JointStack, select_screw_length
from design_state import (
    ChildRef,
    Component,
    Envelope,
    FastenerSpec,
    Frame,
    GeometryRef,
    Interface,
    Mate,
    MateSide,
    PartSpec,
    Project,
    Requirement,
    Transform,
)

CAM_PITCH = 30.0  # Pi HQ camera mount-hole square pattern
PLATE_T = 4.0
BOARD_T = 1.6
INSERT_LEN = 3.4  # M2.5 heat-set
RAIL_ENGAGE = 4.0  # M5 T-nut usable thread depth


def build_state():
    cam_stack = JointStack(layers_mm=[BOARD_T], thread_engagement_target_mm=INSERT_LEN)
    cam_len = select_screw_length(cam_stack, "M2.5")
    rail_stack = JointStack(layers_mm=[PLATE_T], thread_engagement_target_mm=RAIL_ENGAGE)
    rail_len = select_screw_length(rail_stack, "M5")

    entities = [
        Project(
            id="prj-cam-mount-01", title="Pi HQ camera mount on 2020 extrusion",
            created_at="2026-07-09T05:00:00Z", job_class="camera_mount",
            requirements=["req-cam-pattern", "req-printable"],
            components=["cmp-rail-2020", "cmp-mount-plate", "cmp-picam-hq",
                        "cmp-screws-cam", "cmp-screws-rail"],
            assembly_root="asm-root",
        ),
        Requirement(id="req-cam-pattern", kind="interface",
                    text="Plate must carry the Pi HQ cam 30mm hole pattern with M2.5 heat-set inserts",
                    params={"pitch_mm": CAM_PITCH}, verified_by=["chk-interfaces-realized"]),
        Requirement(id="req-printable", kind="manufacturing",
                    text="Plate FDM-printable, walls >= 2mm",
                    params={"min_wall_mm": 2.0}, verified_by=["chk-wall-thickness"]),
        # frames
        Frame(id="frm-world", name="world"),
        Frame(id="frm-rail", name="rail frame", parent="frm-world",
              datum_note="origin at rail mounting face center, Z out of face"),
        Frame(id="frm-plate", name="plate frame", parent="frm-world",
              transform_to_parent="xf-plate", datum_note="origin plate bottom center, Z up"),
        Frame(id="frm-picam", name="picam frame", parent="frm-world",
              transform_to_parent="xf-picam",
              datum_note="origin center of 4-hole pattern, Z out of back of board"),
        Transform(id="xf-plate", solved=False),
        Transform(id="xf-picam", solved=False),
        # components
        Component(id="cmp-rail-2020", name="2020 aluminum extrusion (reference)",
                  kind="standard", frame="frm-rail",
                  source={"library": "lattice-std", "key": "extrusion-2020-v1"},
                  interfaces=["ifc-rail-face"]),
        Component(id="cmp-picam-hq", name="Raspberry Pi HQ Camera board", kind="reference",
                  frame="frm-picam",
                  source={"library": "lattice-std", "key": "rpi-hq-cam-v1"},
                  geometry=GeometryRef(kind="none", bbox_mm=(38.0, 38.0, 18.4)),
                  interfaces=["ifc-picam-holes"]),
        Component(id="cmp-mount-plate", name="camera mount plate", kind="generated",
                  frame="frm-plate", material="PETG",
                  interfaces=["ifc-plate-cam-inserts", "ifc-plate-rail-holes", "ifc-plate-back"]),
        # interfaces (stable named contracts — the only mate targets)
        Interface(id="ifc-rail-face", component="cmp-rail-2020", kind="plane_contact",
                  frame="frm-rail", stable_key="extrusion-2020-v1/face",
                  spec={"origin_in_frame": [0, 0, 0], "normal": [0, 0, 1]}),
        Interface(id="ifc-picam-holes", component="cmp-picam-hq", kind="hole_pattern",
                  frame="frm-picam", stable_key="rpi-hq-cam-v1/mount-holes",
                  spec={"pattern": "rect", "nx": 2, "ny": 2, "dx_mm": CAM_PITCH,
                        "dy_mm": CAM_PITCH, "hole_dia_mm": 2.7, "depth_mm": "thru",
                        "body_thickness_mm": BOARD_T,
                        "installation_sequence": "preinstall_before_mating",
                        "origin_in_frame": [0, 0, 0], "normal": [0, 0, -1]}),
        Interface(id="ifc-plate-cam-inserts", component="cmp-mount-plate", kind="boss_pattern",
                  frame="frm-plate", stable_key="spec-mount-plate/cam-inserts",
                  spec={"pattern": "rect", "nx": 2, "ny": 2, "dx_mm": CAM_PITCH,
                        "dy_mm": CAM_PITCH, "hole_dia_mm": 3.6, "depth_mm": "thru",
                        "origin_in_frame": [0, 0, PLATE_T], "normal": [0, 0, 1],
                        "insert": "M2.5 heat-set"}),
        Interface(id="ifc-plate-rail-holes", component="cmp-mount-plate", kind="hole_pattern",
                  frame="frm-plate", stable_key="spec-mount-plate/rail-holes",
                  spec={"pattern": "line", "n": 2, "pitch_mm": 20.0, "axis": "y",
                        "hole_dia_mm": 5.5, "depth_mm": "thru",
                        "installation_sequence": "preinstall_before_mating",
                        "origin_in_frame": [0, 0, PLATE_T], "normal": [0, 0, 1]}),
        Interface(id="ifc-plate-back", component="cmp-mount-plate", kind="plane_contact",
                  frame="frm-plate", stable_key="spec-mount-plate/back",
                  spec={"origin_in_frame": [0, 0, 0], "normal": [0, 0, -1]}),
        # mates: rail -> plate -> camera (tree of mates, ADR-007)
        Mate(id="mate-plate-to-rail", kind="plane_on_plane",
             a=MateSide(component="cmp-rail-2020", interface="ifc-rail-face"),
             b=MateSide(component="cmp-mount-plate", interface="ifc-plate-back")),
        Mate(id="mate-cam-to-plate", kind="hole_pattern_align",
             a=MateSide(component="cmp-mount-plate", interface="ifc-plate-cam-inserts"),
             b=MateSide(component="cmp-picam-hq", interface="ifc-picam-holes"),
             params={"offset_mm": 0.0}),
        # generated part contract
        PartSpec(id="spec-mount-plate", component="cmp-mount-plate",
                 description="Plate joining Pi HQ cam pattern to 2020 extrusion",
                 must_satisfy_interfaces=["ifc-plate-cam-inserts", "ifc-plate-rail-holes"],
                 template="plate",
                 parameters={"size_mm": 50.0, "thickness_mm": PLATE_T, "fillet_mm": 3.0},
                 envelope_bbox_mm=Envelope(min=(-26.0, -26.0, -0.1), max=(26.0, 26.0, 4.1)),
                 material="PETG", process="FDM", cad_backend="cadquery",
                 postconditions=["chk-solid", "chk-interfaces-realized", "chk-wall-thickness"]),
        # fasteners (lengths chosen deterministically from joint stacks)
        Component(id="cmp-screws-cam", name="camera screws", kind="fastener",
                  source={"vendor": "McMaster-Carr", "mpn": "92095A458"},
                  fastener=FastenerSpec(
                      standard="LATTICE-FASTENER-POLICY", thread="M2.5",
                      length_mm=cam_len, head="button",
                      head_dia_mm=4.7, head_h_mm=1.5, qty=4,
                      joins=["cmp-picam-hq", "cmp-mount-plate"],
                      through_interfaces=["ifc-picam-holes"],
                      nut_or_thread={"kind": "heat_set_insert", "spec": "M2.5 x 3.4mm",
                                     "at_interface": "ifc-plate-cam-inserts"})),
        Component(id="cmp-screws-rail", name="rail screws", kind="fastener",
                  source={"vendor": "McMaster-Carr", "mpn": "91290A232"},
                  fastener=FastenerSpec(
                      standard="ISO 4762", thread="M5", length_mm=rail_len, head="cap",
                      head_dia_mm=8.5, head_h_mm=5.0, qty=2,
                      joins=["cmp-mount-plate", "cmp-rail-2020"],
                      through_interfaces=["ifc-plate-rail-holes"],
                      nut_or_thread={"kind": "t_nut", "spec": "2020 M5 T-nut"})),
    ]

    from design_state import AssemblyNode
    entities.append(AssemblyNode(
        id="asm-root", name="camera mount assembly",
        children=[ChildRef(node="cmp-rail-2020", frame="frm-rail"),
                  ChildRef(node="cmp-mount-plate", frame="frm-plate"),
                  ChildRef(node="cmp-picam-hq", frame="frm-picam")],
        mates=["mate-plate-to-rail", "mate-cam-to-plate"],
    ))

    stacks = {"cmp-screws-cam": cam_stack, "cmp-screws-rail": rail_stack}
    return entities, stacks


def hole_probes_for(interface: Interface) -> list[dict]:
    """Derive part-local hole probes from an interface spec (single source of truth)."""
    s = interface.spec
    ox, oy, oz = s.get("origin_in_frame", [0, 0, 0])
    probes = []
    if s.get("pattern") == "rect":
        dx, dy = s["dx_mm"] / 2, s["dy_mm"] / 2
        pts = [(dx, dy), (-dx, dy), (-dx, -dy), (dx, -dy)]
    elif s.get("pattern") == "line":
        p = s["pitch_mm"] / 2
        pts = [(0, p), (0, -p)] if s.get("axis", "x") == "y" else [(p, 0), (-p, 0)]
    else:
        return []
    for i, (x, y) in enumerate(pts):
        probes.append({"id": f"{interface.id}-{i}", "origin": [ox + x, oy + y, oz / 2],
                       "axis": [0, 0, 1], "dia_mm": s["hole_dia_mm"], "thru": True})
    return probes


from cad_ir import Fault  # noqa: E402

BREAK_FAULTS = {"spec-mount-plate": [Fault(kind="shift_holes", interface="ifc-plate-cam-inserts", dx_mm=3.0)]}
