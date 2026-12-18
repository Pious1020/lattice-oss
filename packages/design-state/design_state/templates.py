"""Parameterized generic state-builder templates.

De-hardcodes the example state builders (examples/adapter_plate/state_builder.py)
into reusable functions: given a project id and pattern/size parameters, build a
full set of design-state entities (Project, requirements, frames, reference
components, a generated part spec, mates, and sized fasteners).

Pattern dicts (interface spec-style) accept either a rect layout
(``nx``, ``ny``, ``dx``, ``dy``) or a line layout (``n``, ``pitch``, ``axis``),
plus ``hole_dia_mm`` and ``thread``. Optional ``engage_mm`` /
``ref_thickness_mm`` override the deterministic defaults used for fastener
sizing.
"""

from __future__ import annotations

from typing import Any

from bom.fasteners import HEADS, HEAT_SET_INSERTS, THREADS, JointStack, clearance_hole, select_screw_length
from design_state.library import instantiate
from design_state.models import (
    AssemblyNode,
    ChildRef,
    Component,
    Entity,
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

DEFAULT_MARGIN_MM = 10.0
DEFAULT_REF_THICKNESS_MM = 2.0
DEFAULT_BRACKET_THICKNESS_MM = 4.0


def _slug(project_id: str) -> str:
    return project_id[4:] if project_id.startswith("prj-") else project_id


def _pattern_to_spec(pattern: dict[str, Any]) -> dict[str, Any]:
    """Normalize a pattern dict into the assembly_graph.patterns spec shape."""
    if "n" in pattern and "pitch" in pattern:
        spec: dict[str, Any] = {
            "pattern": "line",
            "n": pattern["n"],
            "pitch_mm": pattern["pitch"],
            "axis": pattern.get("axis", "x"),
        }
    else:
        spec = {
            "pattern": "rect",
            "nx": pattern["nx"],
            "ny": pattern["ny"],
            "dx_mm": pattern["dx"],
            "dy_mm": pattern["dy"],
        }
    spec["hole_dia_mm"] = pattern["hole_dia_mm"]
    return spec


def _pattern_extent_mm(spec: dict[str, Any]) -> tuple[float, float]:
    if spec["pattern"] == "rect":
        return float(spec["dx_mm"]), float(spec["dy_mm"])
    if spec["pattern"] == "line":
        pitch = float(spec["pitch_mm"])
        return (pitch, 0.0) if spec.get("axis", "x") == "x" else (0.0, pitch)
    return (0.0, 0.0)


def _pattern_count(spec: dict[str, Any]) -> int:
    if spec["pattern"] == "rect":
        return int(spec["nx"]) * int(spec["ny"])
    if spec["pattern"] == "line":
        return int(spec["n"])
    return 1


def _bbox_from_pattern(
    spec: dict[str, Any], thickness_mm: float, margin_mm: float = DEFAULT_MARGIN_MM
) -> tuple[float, float, float]:
    ex, ey = _pattern_extent_mm(spec)
    return (max(ex, 1.0) + margin_mm, max(ey, 1.0) + margin_mm, thickness_mm)


def _infer_thread_from_hole_dia(hole_dia_mm: float) -> str:
    """Nearest thread whose normal-fit clearance hole matches a given diameter."""
    return min(THREADS, key=lambda t: abs(THREADS[t][3] - hole_dia_mm))


def adapter_plate_template(
    project_id: str,
    pattern_a: dict[str, Any],
    pattern_b: dict[str, Any],
    plate_size_mm: float,
    thickness_mm: float,
    center_bore_dia_mm: float | None = None,
) -> tuple[list[Entity], dict[str, JointStack]]:
    """Build a generic adapter-plate assembly joining two hole/boss patterns.

    Component A's screws thread directly into A (tapped_hole, like a motor
    face); component B's screws land in heat-set inserts molded into the
    generated plate. Mirrors examples/adapter_plate/state_builder.py, fully
    parameterized.
    """
    slug = _slug(project_id)
    spec_a = _pattern_to_spec(pattern_a)
    spec_b = _pattern_to_spec(pattern_b)
    thread_a, thread_b = pattern_a["thread"], pattern_b["thread"]

    nominal_a = THREADS[thread_a][0]
    engage_a = float(pattern_a.get("engage_mm", 1.5 * nominal_a))
    ref_b_thickness = float(pattern_b.get("ref_thickness_mm", DEFAULT_REF_THICKNESS_MM))
    insert_len_b, boss_dia_b, _min_od_b = HEAT_SET_INSERTS[thread_b]

    a_stack = JointStack(layers_mm=[thickness_mm], thread_engagement_target_mm=engage_a)
    a_len = select_screw_length(a_stack, thread_a)
    b_stack = JointStack(layers_mm=[ref_b_thickness], thread_engagement_target_mm=insert_len_b)
    b_len = select_screw_length(b_stack, thread_b)
    if a_len is None or b_len is None:
        raise ValueError(
            f"adapter_plate_template({project_id!r}): no standard screw length satisfies "
            f"the requested stack (a_len={a_len}, b_len={b_len}) — adjust thickness_mm / "
            "engage_mm / ref_thickness_mm"
        )

    frm_world, frm_a, frm_plate, frm_b = (
        f"frm-{slug}-world", f"frm-{slug}-a", f"frm-{slug}-plate", f"frm-{slug}-b",
    )
    xf_plate, xf_b = f"xf-{slug}-plate", f"xf-{slug}-b"
    cmp_a, cmp_plate, cmp_b = f"cmp-{slug}-a", f"cmp-{slug}-plate", f"cmp-{slug}-b"
    cmp_screws_a, cmp_screws_b = f"cmp-{slug}-screws-a", f"cmp-{slug}-screws-b"
    ifc_a, ifc_b = f"ifc-{slug}-a-holes", f"ifc-{slug}-b-holes"
    ifc_plate_a, ifc_plate_b = f"ifc-{slug}-plate-a-holes", f"ifc-{slug}-plate-b-inserts"
    spec_plate = f"spec-{slug}-plate"
    mate_a_plate, mate_plate_b = f"mate-{slug}-a-to-plate", f"mate-{slug}-plate-to-b"
    asm_root = f"asm-{slug}-root"
    req_a, req_b, req_print = f"req-{slug}-pattern-a", f"req-{slug}-pattern-b", f"req-{slug}-printable"

    entities: list[Entity] = [
        Project(
            id=project_id, title=f"Adapter plate ({slug})", created_at="2026-07-09T00:00:00Z",
            job_class="adapter_plate", requirements=[req_a, req_b, req_print],
            components=[cmp_a, cmp_plate, cmp_b, cmp_screws_a, cmp_screws_b],
            assembly_root=asm_root,
        ),
        Requirement(id=req_a, kind="interface",
                    text=f"Adapter must carry pattern A ({thread_a} bolt pattern)",
                    params={"thread": thread_a}, verified_by=["chk-interfaces-realized"]),
        Requirement(id=req_b, kind="interface",
                    text=f"Adapter must carry pattern B ({thread_b} heat-set inserts)",
                    params={"thread": thread_b}, verified_by=["chk-interfaces-realized"]),
        Requirement(id=req_print, kind="manufacturing", text="Adapter FDM-printable, walls >= 2mm",
                    params={"min_wall_mm": 2.0}, verified_by=["chk-wall-thickness"]),
        Frame(id=frm_world, name="world"),
        Frame(id=frm_a, name="component A frame", parent=frm_world,
              datum_note="origin at A's mounting face center, Z out of face"),
        Frame(id=frm_plate, name="plate frame", parent=frm_world, transform_to_parent=xf_plate,
              datum_note="origin plate bottom center, Z up"),
        Frame(id=frm_b, name="component B frame", parent=frm_world, transform_to_parent=xf_b,
              datum_note="origin center of B's hole pattern, Z out of back"),
        Transform(id=xf_plate, solved=False),
        Transform(id=xf_b, solved=False),
        Component(id=cmp_a, name="component A (reference)", kind="reference", frame=frm_a,
                  source={"library": "template", "key": "pattern-a"},
                  geometry=GeometryRef(kind="none", bbox_mm=_bbox_from_pattern(spec_a, engage_a * 2)),
                  interfaces=[ifc_a]),
        Component(id=cmp_b, name="component B (reference)", kind="reference", frame=frm_b,
                  source={"library": "template", "key": "pattern-b"},
                  geometry=GeometryRef(kind="none", bbox_mm=_bbox_from_pattern(spec_b, ref_b_thickness)),
                  interfaces=[ifc_b]),
        Component(id=cmp_plate, name="adapter plate", kind="generated", frame=frm_plate,
                  material="PETG", interfaces=[ifc_plate_a, ifc_plate_b]),
        Interface(id=ifc_a, component=cmp_a, kind="hole_pattern", frame=frm_a,
                  stable_key=f"{slug}/pattern-a",
                  spec={**spec_a, "thread": thread_a, "depth_mm": engage_a,
                        "origin_in_frame": [0, 0, 0], "normal": [0, 0, 1]}),
        Interface(id=ifc_b, component=cmp_b, kind="hole_pattern", frame=frm_b,
                  stable_key=f"{slug}/pattern-b",
                  spec={**spec_b, "thread": thread_b, "depth_mm": "thru",
                        "origin_in_frame": [0, 0, 0], "normal": [0, 0, -1]}),
        Interface(id=ifc_plate_a, component=cmp_plate, kind="hole_pattern", frame=frm_plate,
                  stable_key=f"{spec_plate}/a-holes",
                  spec={**spec_a, "hole_dia_mm": clearance_hole(thread_a), "depth_mm": "thru",
                        "origin_in_frame": [0, 0, 0], "normal": [0, 0, -1]}),
        Interface(id=ifc_plate_b, component=cmp_plate, kind="boss_pattern", frame=frm_plate,
                  stable_key=f"{spec_plate}/b-inserts",
                  spec={**spec_b, "hole_dia_mm": boss_dia_b, "depth_mm": "thru",
                        "origin_in_frame": [0, 0, thickness_mm], "normal": [0, 0, 1],
                        "insert": f"{thread_b} heat-set"}),
        Mate(id=mate_a_plate, kind="hole_pattern_align",
             a=MateSide(component=cmp_a, interface=ifc_a),
             b=MateSide(component=cmp_plate, interface=ifc_plate_a),
             params={"offset_mm": 0.0}),
        Mate(id=mate_plate_b, kind="hole_pattern_align",
             a=MateSide(component=cmp_plate, interface=ifc_plate_b),
             b=MateSide(component=cmp_b, interface=ifc_b),
             params={"offset_mm": 0.0}),
        PartSpec(id=spec_plate, component=cmp_plate,
                 description="Plate joining pattern A to pattern B",
                 must_satisfy_interfaces=[ifc_plate_a, ifc_plate_b], template="plate",
                 parameters={"size_mm": plate_size_mm, "thickness_mm": thickness_mm,
                             "center_bore_dia_mm": center_bore_dia_mm, "fillet_mm": 3.0},
                 envelope_bbox_mm=Envelope(
                     min=(-plate_size_mm / 2, -plate_size_mm / 2, -0.1),
                     max=(plate_size_mm / 2, plate_size_mm / 2, thickness_mm + 0.1)),
                 material="PETG", process="FDM", cad_backend="cadquery",
                 postconditions=["chk-solid", "chk-interfaces-realized", "chk-wall-thickness"]),
        Component(id=cmp_screws_a, name="pattern-A screws", kind="fastener",
                  source={"vendor": "generic", "mpn": f"fastener-{thread_a}"},
                  fastener=FastenerSpec(
                      standard="ISO 4762", thread=thread_a, length_mm=a_len, head="cap",
                      head_dia_mm=HEADS[("ISO 4762", thread_a)][0],
                      head_h_mm=HEADS[("ISO 4762", thread_a)][1], qty=_pattern_count(spec_a),
                      joins=[cmp_plate, cmp_a], through_interfaces=[ifc_plate_a],
                      nut_or_thread={"kind": "tapped_hole",
                                     "spec": f"{thread_a} thread cut in component A",
                                     "at_interface": ifc_a})),
        Component(id=cmp_screws_b, name="pattern-B screws", kind="fastener",
                  source={"vendor": "generic", "mpn": f"fastener-{thread_b}"},
                  fastener=FastenerSpec(
                      standard="ISO 7380", thread=thread_b, length_mm=b_len, head="button",
                      head_dia_mm=HEADS[("ISO 7380", thread_b)][0],
                      head_h_mm=HEADS[("ISO 7380", thread_b)][1], qty=_pattern_count(spec_b),
                      joins=[cmp_b, cmp_plate], through_interfaces=[ifc_b],
                      nut_or_thread={"kind": "heat_set_insert",
                                     "spec": f"{thread_b} x {insert_len_b}mm",
                                     "at_interface": ifc_plate_b})),
    ]
    entities.append(AssemblyNode(
        id=asm_root, name="adapter plate assembly",
        children=[ChildRef(node=cmp_a, frame=frm_a), ChildRef(node=cmp_plate, frame=frm_plate),
                  ChildRef(node=cmp_b, frame=frm_b)],
        mates=[mate_a_plate, mate_plate_b],
    ))

    stacks = {cmp_screws_a: a_stack, cmp_screws_b: b_stack}
    return entities, stacks


def camera_mount_template(
    project_id: str,
    cam_key: str = "rpi-hq-cam-v1",
    standoff_mm: float = 20.0,
) -> tuple[list[Entity], dict[str, JointStack]]:
    """Build a plate + standoff mount for a library camera (or similar reference part).

    The generated plate carries heat-set inserts matching the camera's own
    mount-hole pattern; the mate offset encodes the standoff height.
    """
    slug = _slug(project_id)
    frm_world = f"frm-{slug}-world"
    frm_plate = f"frm-{slug}-plate"
    frm_cam = f"frm-{slug}-cam"
    xf_cam = f"xf-{slug}-cam"
    cmp_plate = f"cmp-{slug}-plate"
    cmp_cam = f"cmp-{slug}-cam"
    cmp_screws = f"cmp-{slug}-screws-cam"
    ifc_plate_mount = f"ifc-{slug}-plate-mount"
    spec_plate = f"spec-{slug}-plate"
    mate_plate_cam = f"mate-{slug}-plate-to-cam"
    asm_root = f"asm-{slug}-root"
    req_pattern, req_print = f"req-{slug}-cam-pattern", f"req-{slug}-printable"

    cam_comp, cam_ifcs = instantiate(cam_key, cmp_cam, frm_cam)
    mount_ifc = next(i for i in cam_ifcs if i.kind in ("hole_pattern", "boss_pattern"))
    thread = _infer_thread_from_hole_dia(float(mount_ifc.spec["hole_dia_mm"]))
    insert_len, boss_dia, _min_od = HEAT_SET_INSERTS[thread]
    cam_thickness = float((cam_comp.geometry.bbox_mm or (0, 0, DEFAULT_REF_THICKNESS_MM))[2])

    screw_stack = JointStack(layers_mm=[standoff_mm, cam_thickness], thread_engagement_target_mm=insert_len)
    screw_len = select_screw_length(screw_stack, thread)
    if screw_len is None:
        raise ValueError(
            f"camera_mount_template({project_id!r}): no standard screw length satisfies "
            f"standoff_mm={standoff_mm}, cam thickness={cam_thickness} for thread {thread}"
        )

    mount_spec = {k: v for k, v in mount_ifc.spec.items() if k not in ("origin_in_frame", "normal")}
    plate_size = max(_pattern_extent_mm(mount_spec)) + 2 * DEFAULT_MARGIN_MM

    entities: list[Entity] = [
        Project(
            id=project_id, title=f"Camera mount ({slug})", created_at="2026-07-09T00:00:00Z",
            job_class="camera_mount", requirements=[req_pattern, req_print],
            components=[cmp_plate, cmp_cam, cmp_screws], assembly_root=asm_root,
        ),
        Requirement(id=req_pattern, kind="interface",
                    text=f"Mount must carry the {cam_key} mount-hole pattern with a "
                         f"{standoff_mm}mm standoff",
                    params={"thread": thread, "standoff_mm": standoff_mm},
                    verified_by=["chk-interfaces-realized"]),
        Requirement(id=req_print, kind="manufacturing", text="Mount FDM-printable, walls >= 2mm",
                    params={"min_wall_mm": 2.0}, verified_by=["chk-wall-thickness"]),
        Frame(id=frm_world, name="world"),
        Frame(id=frm_plate, name="mount plate frame", parent=frm_world,
              datum_note="origin plate bottom center, Z up"),
        Frame(id=frm_cam, name="camera frame", parent=frm_world, transform_to_parent=xf_cam,
              datum_note="origin center of camera's hole pattern, Z out of back"),
        Transform(id=xf_cam, solved=False),
        cam_comp,
        *cam_ifcs,
        Component(id=cmp_plate, name="camera standoff plate", kind="generated", frame=frm_plate,
                  material="PETG", interfaces=[ifc_plate_mount]),
        Interface(id=ifc_plate_mount, component=cmp_plate, kind="boss_pattern", frame=frm_plate,
                  stable_key=f"{spec_plate}/mount",
                  spec={**mount_spec, "hole_dia_mm": boss_dia, "depth_mm": "thru",
                        "origin_in_frame": [0, 0, DEFAULT_BRACKET_THICKNESS_MM], "normal": [0, 0, 1],
                        "insert": f"{thread} heat-set"}),
        Mate(id=mate_plate_cam, kind="hole_pattern_align",
             a=MateSide(component=cmp_plate, interface=ifc_plate_mount),
             b=MateSide(component=cmp_cam, interface=mount_ifc.id),
             params={"offset_mm": standoff_mm}),
        PartSpec(id=spec_plate, component=cmp_plate,
                 description=f"Standoff plate mounting {cam_key}",
                 must_satisfy_interfaces=[ifc_plate_mount], template="plate",
                 parameters={"size_mm": plate_size, "thickness_mm": DEFAULT_BRACKET_THICKNESS_MM,
                             "fillet_mm": 3.0},
                 envelope_bbox_mm=Envelope(
                     min=(-plate_size / 2, -plate_size / 2, -0.1),
                     max=(plate_size / 2, plate_size / 2, DEFAULT_BRACKET_THICKNESS_MM + 0.1)),
                 material="PETG", process="FDM", cad_backend="cadquery",
                 postconditions=["chk-solid", "chk-interfaces-realized", "chk-wall-thickness"]),
        Component(id=cmp_screws, name="camera mount screws", kind="fastener",
                  source={"vendor": "generic", "mpn": f"fastener-{thread}"},
                  fastener=FastenerSpec(
                      standard="ISO 7380", thread=thread, length_mm=screw_len, head="button",
                      head_dia_mm=HEADS[("ISO 7380", thread)][0],
                      head_h_mm=HEADS[("ISO 7380", thread)][1], qty=_pattern_count(mount_spec),
                      joins=[cmp_cam, cmp_plate], through_interfaces=[mount_ifc.id],
                      nut_or_thread={"kind": "heat_set_insert",
                                     "spec": f"{thread} x {insert_len}mm",
                                     "at_interface": ifc_plate_mount})),
    ]
    entities.append(AssemblyNode(
        id=asm_root, name="camera mount assembly",
        children=[ChildRef(node=cmp_plate, frame=frm_plate), ChildRef(node=cmp_cam, frame=frm_cam)],
        mates=[mate_plate_cam],
    ))

    stacks = {cmp_screws: screw_stack}
    return entities, stacks
