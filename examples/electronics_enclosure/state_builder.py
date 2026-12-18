"""Design state for the electronics enclosure example (assembly-first, state = truth).

Second end-to-end example (T-080): a two-part FDM enclosure (base + lid) for a
generic 60x40mm PCB. Mirrors examples/camera_mount/state_builder.py, extended
for TWO generated parts (base, lid) instead of one.
"""

from bom import HEAT_SET_INSERTS, JointStack, clearance_hole, select_screw_length
from design_state import (
    AssemblyNode,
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

# PCB
PCB_X = 60.0
PCB_Y = 40.0
PCB_T = 1.6
PCB_HOLE_PITCH_X = 52.0
PCB_HOLE_PITCH_Y = 32.0

# enclosure
FLOOR_T = 2.0
WALL_T = 2.0
ENC_HEIGHT = 20.0
STANDOFF_HEIGHT = 5.0
STANDOFF_OD = 7.0
LID_T = 2.0
INNER_CLEARANCE = 12.0  # PCB edge -> inner wall face; leaves room for separate lid bosses
CORNER_INSET = 12.0  # base outer edge -> lid boss center (clears chk-edge-distance)
FILLET_MM = 3.0

BASE_L = PCB_X + 2 * INNER_CLEARANCE + 2 * WALL_T
BASE_W = PCB_Y + 2 * INNER_CLEARANCE + 2 * WALL_T
LID_BOSS_DX = BASE_L - 2 * CORNER_INSET
LID_BOSS_DY = BASE_W - 2 * CORNER_INSET

# heat-set insert (M3): (length_mm, boss_hole_dia_mm, min_boss_od_mm)
INSERT_LEN, INSERT_HOLE_DIA, _ = HEAT_SET_INSERTS["M3"]
CLEARANCE_DIA = clearance_hole("M3", "normal")


def build_state():
    pcb_screw_stack = JointStack(layers_mm=[PCB_T], thread_engagement_target_mm=INSERT_LEN)
    pcb_screw_len = select_screw_length(pcb_screw_stack, "M3")
    lid_screw_stack = JointStack(layers_mm=[LID_T], thread_engagement_target_mm=INSERT_LEN)
    lid_screw_len = select_screw_length(lid_screw_stack, "M3")

    entities = [
        Project(
            id="prj-enclosure-01", title="Electronics enclosure for generic 60x40mm PCB",
            created_at="2026-07-09T05:00:00Z", job_class="electronics_enclosure",
            requirements=["req-pcb-standoffs", "req-printable"],
            components=["cmp-pcb", "cmp-enc-base", "cmp-enc-lid",
                        "cmp-screws-pcb", "cmp-screws-lid"],
            assembly_root="asm-root",
        ),
        Requirement(id="req-pcb-standoffs", kind="interface",
                    text="Base must carry the PCB on M3 heat-set insert standoffs at "
                         "52x32mm hole pattern, standoff height 5mm",
                    params={"pitch_x_mm": PCB_HOLE_PITCH_X, "pitch_y_mm": PCB_HOLE_PITCH_Y,
                            "standoff_height_mm": STANDOFF_HEIGHT},
                    verified_by=["chk-interfaces-realized"]),
        Requirement(id="req-printable", kind="manufacturing",
                    text="Base and lid FDM-printable, floor/walls >= 2mm",
                    params={"min_wall_mm": 2.0}, verified_by=["chk-wall-thickness"]),
        # frames
        Frame(id="frm-world", name="world"),
        Frame(id="frm-base", name="base frame", parent="frm-world",
              datum_note="origin base bottom center (footprint center), Z up"),
        Frame(id="frm-pcb", name="pcb frame", parent="frm-world",
              transform_to_parent="xf-pcb",
              datum_note="origin center of 4-hole pattern, Z up out of top of board"),
        Frame(id="frm-lid", name="lid frame", parent="frm-world",
              transform_to_parent="xf-lid",
              datum_note="origin lid bottom center, Z up out of top face"),
        Transform(id="xf-pcb", solved=False),
        Transform(id="xf-lid", solved=False),
        # components
        Component(id="cmp-pcb", name="generic 60x40mm PCB (reference)", kind="reference",
                  frame="frm-pcb",
                  source={"library": "lattice-std", "key": "generic-pcb-60x40-v1"},
                  geometry=GeometryRef(kind="none", bbox_mm=(PCB_X, PCB_Y, PCB_T)),
                  interfaces=["ifc-pcb-holes"]),
        Component(id="cmp-enc-base", name="enclosure base", kind="generated",
                  frame="frm-base", material="PETG",
                  interfaces=["ifc-base-standoffs", "ifc-base-lid-bosses", "ifc-base-rim"]),
        Component(id="cmp-enc-lid", name="enclosure lid", kind="generated",
                  frame="frm-lid", material="PETG",
                  interfaces=["ifc-lid-holes", "ifc-lid-underside"]),
        # interfaces (stable named contracts — the only mate targets)
        Interface(id="ifc-pcb-holes", component="cmp-pcb", kind="hole_pattern",
                  frame="frm-pcb", stable_key="generic-pcb-60x40-v1/mount-holes",
                  spec={"pattern": "rect", "nx": 2, "ny": 2, "dx_mm": PCB_HOLE_PITCH_X,
                        "dy_mm": PCB_HOLE_PITCH_Y, "hole_dia_mm": CLEARANCE_DIA,
                        "depth_mm": "thru", "installation_sequence": "preinstall_before_mating",
                        "origin_in_frame": [0, 0, 0], "normal": [0, 0, -1]}),
        # insert bores run thru the full post (standoff/boss + floor): the geometry
        # probe only supports full-column holes, and a printed pilot-thru is a
        # normal way to seat a heat-set insert from the top with clear support removal.
        Interface(id="ifc-base-standoffs", component="cmp-enc-base", kind="boss_pattern",
                  frame="frm-base", stable_key="spec-enc-base/pcb-standoffs",
                  spec={"pattern": "rect", "nx": 2, "ny": 2, "dx_mm": PCB_HOLE_PITCH_X,
                        "dy_mm": PCB_HOLE_PITCH_Y, "hole_dia_mm": INSERT_HOLE_DIA,
                        "depth_mm": "thru", "origin_in_frame": [0, 0, FLOOR_T],
                        "boss_height_mm": STANDOFF_HEIGHT, "normal": [0, 0, 1],
                        "insert": "M3 heat-set"}),
        Interface(id="ifc-base-lid-bosses", component="cmp-enc-base", kind="boss_pattern",
                  frame="frm-base", stable_key="spec-enc-base/lid-bosses",
                  spec={"pattern": "rect", "nx": 2, "ny": 2, "dx_mm": LID_BOSS_DX,
                        "dy_mm": LID_BOSS_DY, "hole_dia_mm": INSERT_HOLE_DIA,
                        "depth_mm": "thru", "origin_in_frame": [0, 0, ENC_HEIGHT],
                        "boss_height_mm": 0.0, "normal": [0, 0, 1],
                        "insert": "M3 heat-set"}),
        Interface(id="ifc-base-rim", component="cmp-enc-base", kind="plane_contact",
                  frame="frm-base", stable_key="spec-enc-base/rim",
                  spec={"origin_in_frame": [0, 0, ENC_HEIGHT], "normal": [0, 0, 1]}),
        Interface(id="ifc-lid-holes", component="cmp-enc-lid", kind="hole_pattern",
                  frame="frm-lid", stable_key="spec-enc-lid/mount-holes",
                  spec={"pattern": "rect", "nx": 2, "ny": 2, "dx_mm": LID_BOSS_DX,
                        "dy_mm": LID_BOSS_DY, "hole_dia_mm": CLEARANCE_DIA,
                        "depth_mm": "thru", "installation_sequence": "preinstall_before_mating",
                        "origin_in_frame": [0, 0, LID_T],
                        "normal": [0, 0, 1]}),
        Interface(id="ifc-lid-underside", component="cmp-enc-lid", kind="plane_contact",
                  frame="frm-lid", stable_key="spec-enc-lid/underside",
                  spec={"origin_in_frame": [0, 0, 0], "normal": [0, 0, -1]}),
        # mates: base -> pcb, base -> lid (tree of mates, ADR-007; base is root)
        Mate(id="mate-pcb-to-base", kind="hole_pattern_align",
             a=MateSide(component="cmp-enc-base", interface="ifc-base-standoffs"),
             b=MateSide(component="cmp-pcb", interface="ifc-pcb-holes"),
             params={"offset_mm": STANDOFF_HEIGHT}),
        Mate(id="mate-lid-to-base", kind="hole_pattern_align",
             a=MateSide(component="cmp-enc-base", interface="ifc-base-lid-bosses"),
             b=MateSide(component="cmp-enc-lid", interface="ifc-lid-holes"),
             params={"offset_mm": 0.0}),
        # generated part contracts
        PartSpec(id="spec-enc-base", component="cmp-enc-base",
                 description="Base: floor + walls + PCB standoffs + lid bosses",
                 must_satisfy_interfaces=["ifc-base-standoffs", "ifc-base-lid-bosses"],
                 template="enclosure_base",
                 parameters={"size_x_mm": BASE_L, "size_y_mm": BASE_W, "height_mm": ENC_HEIGHT,
                             "floor_mm": FLOOR_T, "wall_mm": WALL_T,
                             "boss_od_mm": STANDOFF_OD, "fillet_mm": FILLET_MM},
                 envelope_bbox_mm=Envelope(min=(-BASE_L / 2, -BASE_W / 2, -0.1),
                                            max=(BASE_L / 2, BASE_W / 2, ENC_HEIGHT + 0.1)),
                 material="PETG", process="FDM", cad_backend="cadquery",
                 postconditions=["chk-solid", "chk-interfaces-realized", "chk-wall-thickness"]),
        PartSpec(id="spec-enc-lid", component="cmp-enc-lid",
                 description="Lid: flat cover with clearance holes over base's lid bosses",
                 must_satisfy_interfaces=["ifc-lid-holes"],
                 template="enclosure_lid",
                 parameters={"size_x_mm": BASE_L, "size_y_mm": BASE_W, "thickness_mm": LID_T,
                             "fillet_mm": FILLET_MM},
                 envelope_bbox_mm=Envelope(min=(-BASE_L / 2, -BASE_W / 2, -0.1),
                                            max=(BASE_L / 2, BASE_W / 2, LID_T + 0.1)),
                 material="PETG", process="FDM", cad_backend="cadquery",
                 postconditions=["chk-solid", "chk-interfaces-realized", "chk-wall-thickness"]),
        # fasteners (lengths chosen deterministically from joint stacks)
        Component(id="cmp-screws-pcb", name="PCB mounting screws", kind="fastener",
                  source={"vendor": "McMaster-Carr", "mpn": "92095A182"},
                  fastener=FastenerSpec(
                      standard="ISO 7380-1", thread="M3", length_mm=pcb_screw_len, head="button",
                      head_dia_mm=5.7, head_h_mm=1.65, qty=4,
                      joins=["cmp-pcb", "cmp-enc-base"],
                      through_interfaces=["ifc-pcb-holes"],
                      nut_or_thread={"kind": "heat_set_insert", "spec": "M3 x 3.8mm",
                                     "at_interface": "ifc-base-standoffs"})),
        Component(id="cmp-screws-lid", name="lid mounting screws", kind="fastener",
                  source={"vendor": "McMaster-Carr", "mpn": "92095A182"},
                  fastener=FastenerSpec(
                      standard="ISO 7380-1", thread="M3", length_mm=lid_screw_len, head="button",
                      head_dia_mm=5.7, head_h_mm=1.65, qty=4,
                      joins=["cmp-enc-lid", "cmp-enc-base"],
                      through_interfaces=["ifc-lid-holes"],
                      nut_or_thread={"kind": "heat_set_insert", "spec": "M3 x 3.8mm",
                                     "at_interface": "ifc-base-lid-bosses"})),
    ]

    entities.append(AssemblyNode(
        id="asm-root", name="electronics enclosure assembly",
        children=[ChildRef(node="cmp-enc-base", frame="frm-base"),
                  ChildRef(node="cmp-pcb", frame="frm-pcb"),
                  ChildRef(node="cmp-enc-lid", frame="frm-lid")],
        mates=["mate-pcb-to-base", "mate-lid-to-base"],
    ))

    stacks = {"cmp-screws-pcb": pcb_screw_stack, "cmp-screws-lid": lid_screw_stack}
    return entities, stacks


def hole_probes_for(interface: Interface) -> list[dict]:
    """Derive part-local hole probes from an interface spec (single source of truth).

    `origin_in_frame` z is the attachment plane; `boss_height_mm` (default 0) lifts
    that plane to the feature's outer surface, where thru holes start / blind holes
    (heat-set inserts) are cut from. Probe lands at the midpoint of the actual bore.
    """
    s = interface.spec
    ox, oy, oz = s.get("origin_in_frame", [0, 0, 0])
    surface_z = oz + s.get("boss_height_mm", 0.0)
    depth = s.get("depth_mm", "thru")
    probe_z = surface_z / 2 if depth == "thru" else surface_z - float(depth) / 2
    probes = []
    if s.get("pattern") == "rect":
        dx, dy = s["dx_mm"] / 2, s["dy_mm"] / 2
        pts = [(dx, dy), (-dx, dy), (-dx, -dy), (dx, -dy)]
    elif s.get("pattern") == "line":
        p = s["pitch_mm"] / 2
        pts = [(0, p), (0, -p)]
    else:
        return []
    for i, (x, y) in enumerate(pts):
        probes.append({"id": f"{interface.id}-{i}", "origin": [ox + x, oy + y, probe_z],
                       "axis": [0, 0, 1], "dia_mm": s["hole_dia_mm"], "thru": depth == "thru"})
    return probes


from cad_ir import Fault  # noqa: E402

BREAK_FAULTS = {"spec-enc-lid": [Fault(kind="drop_feature", interface="ifc-lid-holes")]}
