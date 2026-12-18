"""Design state for the adapter_plate example (assembly-first, state = truth).

Would normally be produced by the Requirements/Layout agents; here it is
authored deterministically as the reference example for the v0 pipeline.

Adapter joins a NEMA17 stepper motor's bolt pattern to the Pi HQ camera's
30mm square hole pattern, rotated 45 degrees to preserve ligament between the
two patterns (reused here as a generic 4-hole mounting standard, per
examples/camera_mount) — plus a center pilot bore that clears the motor's
register boss.
"""

import math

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

NEMA_PITCH = 31.0  # NEMA17 4-hole M3 bolt pattern
CAM_PITCH = 30.0  # Pi HQ camera mount-hole square pattern (reused as target pattern)
CAM_ROTATION_DEG = 45.0
PLATE_T = 5.0
PLATE_SIZE = 62.0
CENTER_BORE_DIA = 22.2  # clears NEMA17 Ø22 pilot register, +0.2mm
CAM_TARGET_T = 2.0  # printable coupon thickness with measured FDM margin
CAM_TARGET_SIZE = 46.0  # preserves measured edge/head land around the 30mm pattern
NEMA_ENGAGE = 4.5  # thread depth available in the motor's tapped M3 holes
INSERT_LEN = 3.4  # M2.5 heat-set insert length


def _cam_target_points() -> list[list[float]]:
    """Return the 30 mm square's corners after a 45-degree in-plane rotation."""
    rotated_radius = CAM_PITCH / math.sqrt(2.0)
    return [
        [0.0, rotated_radius],
        [-rotated_radius, 0.0],
        [0.0, -rotated_radius],
        [rotated_radius, 0.0],
    ]


def build_state():
    nema_stack = JointStack(layers_mm=[PLATE_T], thread_engagement_target_mm=NEMA_ENGAGE)
    nema_len = select_screw_length(nema_stack, "M3")
    cam_stack = JointStack(layers_mm=[CAM_TARGET_T], thread_engagement_target_mm=INSERT_LEN)
    cam_len = select_screw_length(cam_stack, "M2.5")

    entities = [
        Project(
            id="prj-adapter-plate-01", title="NEMA17-to-PiHQ-cam-pattern adapter plate",
            created_at="2026-07-09T05:00:00Z", job_class="adapter_plate",
            requirements=["req-nema-pattern", "req-cam-pattern", "req-printable"],
            components=["cmp-nema17", "cmp-adapter", "cmp-cam-target",
                        "cmp-screws-nema", "cmp-screws-cam"],
            assembly_root="asm-root",
        ),
        Requirement(id="req-nema-pattern", kind="interface",
                    text="Adapter must carry the NEMA17 31mm M3 bolt pattern with a Ø22.2 pilot bore",
                    params={"pitch_mm": NEMA_PITCH}, verified_by=["chk-interfaces-realized"]),
        Requirement(id="req-cam-pattern", kind="interface",
                    text="Adapter must carry the 45-degree-rotated 30mm cam hole pattern "
                         "with M2.5 heat-set inserts",
                    params={"pitch_mm": CAM_PITCH, "rotation_deg": CAM_ROTATION_DEG},
                    verified_by=["chk-interfaces-realized"]),
        Requirement(id="req-printable", kind="manufacturing",
                    text="Adapter FDM-printable, walls >= 2mm",
                    params={"min_wall_mm": 2.0}, verified_by=["chk-wall-thickness"]),
        # frames
        Frame(id="frm-world", name="world"),
        Frame(id="frm-nema17", name="NEMA17 motor frame", parent="frm-world",
              datum_note="origin at motor face center, Z out of face"),
        Frame(id="frm-adapter", name="adapter frame", parent="frm-world",
              transform_to_parent="xf-adapter", datum_note="origin adapter bottom center, Z up"),
        Frame(id="frm-cam-target", name="cam-target frame", parent="frm-world",
              transform_to_parent="xf-cam-target",
              datum_note="origin center of 4-hole pattern, Z out of back"),
        Transform(id="xf-adapter", solved=False),
        Transform(id="xf-cam-target", solved=False),
        # components
        Component(id="cmp-nema17", name="NEMA17 stepper motor (reference)", kind="reference",
                  frame="frm-nema17",
                  source={"library": "lattice-std", "key": "nema17-v1"},
                  geometry=GeometryRef(kind="none", bbox_mm=(42.3, 42.3, 40.0)),
                  interfaces=["ifc-nema17-holes"]),
        Component(id="cmp-cam-target", name="cam-pattern verification coupon", kind="generated",
                  frame="frm-cam-target", material="PETG",
                  geometry=GeometryRef(
                      kind="none",
                      bbox_mm=(CAM_TARGET_SIZE, CAM_TARGET_SIZE, CAM_TARGET_T),
                  ),
                  interfaces=["ifc-cam-target-holes"]),
        Component(id="cmp-adapter", name="NEMA17-to-cam adapter plate", kind="generated",
                  frame="frm-adapter", material="PETG",
                  interfaces=["ifc-adapter-nema-holes", "ifc-adapter-cam-inserts"]),
        # interfaces (stable named contracts — the only mate targets)
        Interface(id="ifc-nema17-holes", component="cmp-nema17", kind="hole_pattern",
                  frame="frm-nema17", stable_key="nema17-v1/mount-holes",
                  spec={"pattern": "rect", "nx": 2, "ny": 2, "dx_mm": NEMA_PITCH,
                        "dy_mm": NEMA_PITCH, "hole_dia_mm": 3.0, "thread": "M3",
                        "depth_mm": NEMA_ENGAGE, "origin_in_frame": [0, 0, 0],
                        "normal": [0, 0, 1]}),
        Interface(id="ifc-cam-target-holes", component="cmp-cam-target", kind="hole_pattern",
                  frame="frm-cam-target", stable_key="cam-target-v1/mount-holes",
                  spec={"pattern": "rect", "nx": 2, "ny": 2, "dx_mm": CAM_PITCH,
                        "dy_mm": CAM_PITCH, "hole_dia_mm": 2.7, "depth_mm": "thru",
                        "installation_sequence": "preinstall_before_mating",
                        "origin_in_frame": [0, 0, 0], "normal": [0, 0, -1]}),
        Interface(id="ifc-adapter-nema-holes", component="cmp-adapter", kind="hole_pattern",
                  frame="frm-adapter", stable_key="spec-adapter/nema-holes",
                  spec={"pattern": "rect", "nx": 2, "ny": 2, "dx_mm": NEMA_PITCH,
                        "dy_mm": NEMA_PITCH, "hole_dia_mm": 3.4, "depth_mm": "thru",
                        "installation_sequence": "preinstall_before_mating",
                        "origin_in_frame": [0, 0, 0], "normal": [0, 0, -1]}),
        Interface(id="ifc-adapter-cam-inserts", component="cmp-adapter", kind="boss_pattern",
                  frame="frm-adapter", stable_key="spec-adapter/cam-inserts",
                  spec={"pattern": "points", "points": _cam_target_points(),
                        "pitch_mm": CAM_PITCH, "rotation_deg": CAM_ROTATION_DEG,
                        "hole_dia_mm": 3.6, "depth_mm": "thru",
                        "origin_in_frame": [0, 0, PLATE_T], "normal": [0, 0, 1],
                        "insert": "M2.5 heat-set"}),
        # mates: nema17 -> adapter -> cam-target (tree of mates, ADR-007)
        Mate(id="mate-adapter-to-nema", kind="hole_pattern_align",
             a=MateSide(component="cmp-nema17", interface="ifc-nema17-holes"),
             b=MateSide(component="cmp-adapter", interface="ifc-adapter-nema-holes"),
             params={"offset_mm": 0.0}),
        Mate(id="mate-camtarget-to-adapter", kind="hole_pattern_align",
             a=MateSide(component="cmp-adapter", interface="ifc-adapter-cam-inserts"),
             b=MateSide(component="cmp-cam-target", interface="ifc-cam-target-holes"),
             params={"offset_mm": 0.0, "clocking_deg": CAM_ROTATION_DEG}),
        # generated part contract
        PartSpec(id="spec-adapter", component="cmp-adapter",
                 description="Plate joining NEMA17 motor bolt pattern to Pi HQ cam pattern",
                 must_satisfy_interfaces=["ifc-adapter-nema-holes", "ifc-adapter-cam-inserts"],
                 template="plate",
                 parameters={"size_mm": PLATE_SIZE, "thickness_mm": PLATE_T,
                             "center_bore_dia_mm": CENTER_BORE_DIA, "fillet_mm": 3.0},
                 envelope_bbox_mm=Envelope(
                     min=(-PLATE_SIZE / 2, -PLATE_SIZE / 2, -0.1),
                     max=(PLATE_SIZE / 2, PLATE_SIZE / 2, PLATE_T + 0.1),
                 ),
                 material="PETG", process="FDM", cad_backend="cadquery",
                 postconditions=["chk-solid", "chk-interfaces-realized", "chk-wall-thickness"]),
        PartSpec(
            id="spec-cam-target",
            component="cmp-cam-target",
            description="Printable verification coupon for the camera pattern",
            must_satisfy_interfaces=["ifc-cam-target-holes"],
            template="plate",
            parameters={
                "size_mm": CAM_TARGET_SIZE,
                "thickness_mm": CAM_TARGET_T,
                "fillet_mm": 2.0,
            },
            envelope_bbox_mm=Envelope(
                min=(-CAM_TARGET_SIZE / 2, -CAM_TARGET_SIZE / 2, -0.1),
                max=(CAM_TARGET_SIZE / 2, CAM_TARGET_SIZE / 2, CAM_TARGET_T + 0.1),
            ),
            material="PETG",
            process="FDM",
            cad_backend="cadquery",
            postconditions=[
                "chk-solid",
                "chk-interfaces-realized",
                "chk-wall-thickness",
            ],
        ),
        # fasteners (lengths chosen deterministically from joint stacks)
        Component(id="cmp-screws-nema", name="motor screws", kind="fastener",
                  source={"vendor": "McMaster-Carr", "mpn": "91290A115"},
                  fastener=FastenerSpec(
                      standard="ISO 4762", thread="M3", length_mm=nema_len, head="cap",
                      head_dia_mm=5.5, head_h_mm=3.0, qty=4,
                      joins=["cmp-adapter", "cmp-nema17"],
                      through_interfaces=["ifc-adapter-nema-holes"],
                      nut_or_thread={"kind": "tapped_hole", "spec": "M3 thread cut in motor face",
                                     "at_interface": "ifc-nema17-holes"})),
        Component(id="cmp-screws-cam", name="cam-side screws", kind="fastener",
                  source={"vendor": "McMaster-Carr", "mpn": "92095A458"},
                  fastener=FastenerSpec(
                      standard="LATTICE-FASTENER-POLICY", thread="M2.5",
                      length_mm=cam_len, head="button",
                      head_dia_mm=4.7, head_h_mm=1.5, qty=4,
                      joins=["cmp-cam-target", "cmp-adapter"],
                      through_interfaces=["ifc-cam-target-holes"],
                      nut_or_thread={"kind": "heat_set_insert", "spec": "M2.5 x 3.4mm",
                                     "at_interface": "ifc-adapter-cam-inserts"})),
    ]

    from design_state import AssemblyNode
    entities.append(AssemblyNode(
        id="asm-root", name="adapter plate assembly",
        children=[ChildRef(node="cmp-nema17", frame="frm-nema17"),
                  ChildRef(node="cmp-adapter", frame="frm-adapter"),
                  ChildRef(node="cmp-cam-target", frame="frm-cam-target")],
        mates=["mate-adapter-to-nema", "mate-camtarget-to-adapter"],
    ))

    stacks = {"cmp-screws-nema": nema_stack, "cmp-screws-cam": cam_stack}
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
        pts = [(0, p), (0, -p)]
    elif s.get("pattern") == "points":
        pts = [(float(point[0]), float(point[1])) for point in s["points"]]
    else:
        return []
    for i, (x, y) in enumerate(pts):
        probes.append({"id": f"{interface.id}-{i}", "origin": [ox + x, oy + y, oz / 2],
                       "axis": [0, 0, 1], "dia_mm": s["hole_dia_mm"], "thru": True})
    return probes


from cad_ir import Fault  # noqa: E402

BREAK_FAULTS = {"spec-adapter": [Fault(kind="wrong_diameter", interface="ifc-adapter-nema-holes", dia_mm=2.0)]}
