"""Broken-input suite (U41): deliberately bad design states, and whether the
engine fails *gracefully* on them instead of raising.

"Graceful" means one of:
  - design_state.integrity.check_integrity() catches the problem before any
    run is attempted (integrity errors never even reach DesignRunController), or
  - DesignRunController.execute() runs to completion with result.state ==
    FAILED and the offending check among the hard failures.

An uncaught exception anywhere in that path is NOT graceful — that's the bug
this suite hunts for.

Cases build on plate-style parts (camera_mount/adapter_plate patterns, see
examples/adapter_plate/state_builder.py) so they don't depend on enclosure
probing behavior:

1. impossible:    M3 clearance hole 1.5mm from the plate edge (chk-edge-distance).
2. contradictory: PartSpec envelope smaller than the base plate footprint (chk-bbox).
3. ambiguous:     fastener through_interfaces points at a missing interface
                  (design_state.integrity.check_integrity, caught before any run).
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from bom import JointStack
from design_state import (
    AssemblyNode,
    ChildRef,
    Component,
    Entity,
    Envelope,
    FastenerSpec,
    Frame,
    Interface,
    Mate,
    MateSide,
    PartSpec,
    Project,
    Transform,
)
from design_state.integrity import check_integrity


def _base_plate_entities(
    hole_spec: dict[str, Any],
    envelope: Envelope,
    plate_size_mm: float = 50.0,
    thickness_mm: float = 5.0,
) -> tuple[list[Entity], dict[str, JointStack]]:
    """A minimal, otherwise-valid plate assembly (adapter_plate pattern): one
    reference component mated to one generated plate. *hole_spec* becomes the
    plate's mounting-hole interface; *envelope* becomes the PartSpec's bbox."""
    entities: list[Entity] = [
        Project(
            id="prj-broken-01", title="broken-input plate fixture",
            created_at="2026-07-09T05:00:00Z", job_class="adapter_plate",
            components=["cmp-rail-ref", "cmp-plate"],
            assembly_root="asm-root",
        ),
        Frame(id="frm-world", name="world"),
        Frame(id="frm-rail", name="rail frame", parent="frm-world",
              datum_note="origin at rail mounting face center, Z out of face"),
        Frame(id="frm-plate", name="plate frame", parent="frm-world",
              transform_to_parent="xf-plate", datum_note="origin plate bottom center, Z up"),
        Transform(id="xf-plate", solved=False),
        Component(id="cmp-rail-ref", name="mounting rail (reference)", kind="standard",
                  frame="frm-rail", source={"library": "lattice-std", "key": "rail-v1"},
                  interfaces=["ifc-rail-face"]),
        Component(id="cmp-plate", name="broken-fixture plate", kind="generated",
                  frame="frm-plate", material="PETG",
                  interfaces=["ifc-plate-back", "ifc-plate-holes"]),
        Interface(id="ifc-rail-face", component="cmp-rail-ref", kind="plane_contact",
                  frame="frm-rail", stable_key="rail-v1/face",
                  spec={"origin_in_frame": [0, 0, 0], "normal": [0, 0, 1]}),
        Interface(id="ifc-plate-back", component="cmp-plate", kind="plane_contact",
                  frame="frm-plate", stable_key="spec-plate/back",
                  spec={"origin_in_frame": [0, 0, 0], "normal": [0, 0, -1]}),
        Interface(id="ifc-plate-holes", component="cmp-plate", kind="hole_pattern",
                  frame="frm-plate", stable_key="spec-plate/holes", spec=hole_spec),
        Mate(id="mate-plate-to-rail", kind="plane_on_plane",
             a=MateSide(component="cmp-rail-ref", interface="ifc-rail-face"),
             b=MateSide(component="cmp-plate", interface="ifc-plate-back")),
        PartSpec(id="spec-plate", component="cmp-plate",
                 description="Broken-input fixture plate",
                 must_satisfy_interfaces=["ifc-plate-holes"],
                 template="plate",
                 parameters={"size_mm": plate_size_mm, "thickness_mm": thickness_mm,
                             "fillet_mm": 2.0},
                 envelope_bbox_mm=envelope,
                 material="PETG", process="FDM", cad_backend="cadquery",
                 postconditions=["chk-solid", "chk-interfaces-realized", "chk-wall-thickness"]),
        AssemblyNode(id="asm-root", name="broken-fixture assembly",
                     children=[ChildRef(node="cmp-rail-ref", frame="frm-rail"),
                               ChildRef(node="cmp-plate", frame="frm-plate")],
                     mates=["mate-plate-to-rail"]),
    ]
    return entities, {}


def _build_impossible_edge_distance() -> tuple[list[Entity], dict[str, JointStack]]:
    """M3 clearance hole (3.4mm dia) centered only 1.5mm from the plate edge —
    net edge clearance is negative; chk-edge-distance (hard) must fail."""
    plate_size = 50.0
    half = plate_size / 2.0
    hole_x = half - 1.5  # literal 1.5mm from edge to hole center
    hole_spec = {
        "hole_dia_mm": 3.4, "thread": "M3", "depth_mm": "thru",
        "center_mm": (hole_x, 0.0),
        "origin_in_frame": [hole_x, 0.0, 0.0], "normal": [0, 0, 1],
    }
    envelope = Envelope(min=(-half - 1.0, -half - 1.0, -0.1), max=(half + 1.0, half + 1.0, 5.1))
    return _base_plate_entities(hole_spec, envelope, plate_size_mm=plate_size, thickness_mm=5.0)


def _build_contradictory_envelope() -> tuple[list[Entity], dict[str, JointStack]]:
    """Envelope declared smaller than the base plate it must contain —
    chk-bbox (hard) must fail. Hole stays well clear of edges so this case
    isolates the bbox failure."""
    plate_size = 50.0
    hole_spec = {
        "hole_dia_mm": 2.7, "thread": "M2.5", "pattern": "rect",
        "nx": 2, "ny": 2, "dx_mm": 20.0, "dy_mm": 20.0,
        "origin_in_frame": [0, 0, 0], "normal": [0, 0, 1],
    }
    # Plate footprint is ~50x50; envelope only allows 30x30 -> must fail.
    envelope = Envelope(min=(-15.0, -15.0, -0.1), max=(15.0, 15.0, 5.1))
    return _base_plate_entities(hole_spec, envelope, plate_size_mm=plate_size, thickness_mm=5.0)


def _build_missing_interface_fastener() -> tuple[list[Entity], dict[str, JointStack]]:
    """Fastener's through_interfaces references an interface id that does not
    exist — design_state.integrity.check_integrity must flag this as an error
    before any run is attempted."""
    hole_spec = {
        "hole_dia_mm": 3.4, "thread": "M3", "pattern": "rect",
        "nx": 2, "ny": 2, "dx_mm": 20.0, "dy_mm": 20.0,
        "origin_in_frame": [0, 0, 0], "normal": [0, 0, 1],
    }
    envelope = Envelope(min=(-26.0, -26.0, -0.1), max=(26.0, 26.0, 5.1))
    entities, stacks = _base_plate_entities(hole_spec, envelope)
    entities.append(Component(
        id="cmp-screws-plate", name="plate screws", kind="fastener",
        source={"vendor": "McMaster-Carr", "mpn": "91290A115"},
        fastener=FastenerSpec(
            standard="ISO 4762", thread="M3", length_mm=10.0, head="cap",
            head_dia_mm=5.5, head_h_mm=3.0, qty=4,
            joins=["cmp-plate", "cmp-rail-ref"],
            through_interfaces=["ifc-does-not-exist"],  # <-- dangling reference
            nut_or_thread={"kind": "tapped_hole", "spec": "M3 thread cut in rail face",
                           "at_interface": "ifc-rail-face"}),
    ))
    return entities, stacks


BROKEN_CASES: list[dict[str, Any]] = [
    {
        "id": "broken-edge-distance",
        "kind": "impossible",
        "entities_builder": _build_impossible_edge_distance,
    },
    {
        "id": "broken-bbox-envelope",
        "kind": "contradictory",
        "entities_builder": _build_contradictory_envelope,
    },
    {
        "id": "broken-fastener-integrity",
        "kind": "ambiguous",
        "entities_builder": _build_missing_interface_fastener,
    },
]


def _project_id(entities: list[Entity]) -> str:
    for e in entities:
        if isinstance(e, Project):
            return e.id
    return "prj-unknown"


def run_broken_case(case: dict[str, Any]) -> dict[str, Any]:
    """Execute one BROKEN_CASES entry and report whether the engine handled it
    gracefully. Never raises: any exception is caught and reported as
    graceful=False so the caller can see exactly which case regressed."""
    case_id = case["id"]
    try:
        entities, stacks = case["entities_builder"]()
    except Exception as exc:  # building the fixture itself must not raise
        return {"id": case_id, "graceful": False, "detected_by": [], "error": f"builder raised: {exc}"}

    try:
        issues = check_integrity(entities)
    except Exception as exc:
        return {"id": case_id, "graceful": False, "detected_by": [], "error": f"check_integrity raised: {exc}"}

    integrity_errors = [i for i in issues if i["severity"] == "error"]
    if integrity_errors:
        return {
            "id": case_id, "graceful": True,
            "detected_by": [f"integrity:{i['entity']}:{i['message']}" for i in integrity_errors],
        }

    try:
        from agent_orchestrator import DesignRunController, RunState

        with tempfile.TemporaryDirectory() as tmp:
            # Resolve symlinks (e.g. macOS /var -> /private/var) up front: the
            # controller later does path.relative_to(self.rundir.root), which
            # breaks if out_dir was passed unresolved while artifact paths get
            # resolved somewhere downstream.
            ctrl = DesignRunController(
                run_id=f"run-broken-{case_id}",
                project_id=_project_id(entities),
                entities=entities,
                out_dir=Path(tmp).resolve(),
                joint_stacks=stacks,
            )
            result = ctrl.execute()
    except Exception as exc:
        return {"id": case_id, "graceful": False, "detected_by": [], "error": f"execute() raised: {exc}"}

    if result.state != RunState.FAILED:
        return {
            "id": case_id, "graceful": False, "detected_by": [],
            "error": f"expected RunState.FAILED, got {result.state}",
        }

    from validator import hard_failures

    fails = hard_failures(result.results)
    detected_by = [f.check for f in fails]
    return {"id": case_id, "graceful": bool(detected_by), "detected_by": detected_by}
