"""Deterministic intake for the canonical adapter-plate product family."""

from __future__ import annotations

import math
from typing import Any

from bom import JointStack, select_screw_length
from design_state import (
    AssemblyNode,
    ChildRef,
    Component,
    DesignBrief,
    Entity,
    Envelope,
    FastenerSpec,
    Frame,
    GeometryRef,
    Interface,
    JointStackEvidence,
    Mate,
    MateSide,
    PartSpec,
    Project,
    Requirement,
    Transform,
)

from .manufacturing import infer_manufacturing_process


DEFAULT_ADAPTER_PARAMS: dict[str, object] = {
    "plate_size_mm": 56.0,
    "plate_thickness_mm": 5.0,
    "source_pitch_mm": 31.0,
    "source_hole_dia_mm": 3.4,
    "target_pitch_mm": 20.0,
    "target_hole_dia_mm": 3.4,
    "center_bore_dia_mm": 12.0,
    "fillet_mm": 3.0,
}

_ALLOWED_PARAMS = frozenset(DEFAULT_ADAPTER_PARAMS)
_MIN_LIGAMENT_MM = 2.0
_SOURCE_THREAD_ENGAGEMENT_MM = 4.5
_TARGET_THREAD_ENGAGEMENT_MM = 4.0


def _number(
    params: dict[str, Any],
    key: str,
    *,
    minimum: float,
    maximum: float,
) -> float:
    value = params.get(key, DEFAULT_ADAPTER_PARAMS[key])
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError(f"adapter_plate parameter {key!r} must be a finite number")
    result = float(value)
    if not minimum <= result <= maximum:
        raise ValueError(
            f"adapter_plate parameter {key!r} must be between "
            f"{minimum:g} and {maximum:g} mm"
        )
    return result


def _pattern_points(pitch: float) -> list[tuple[float, float]]:
    half = pitch / 2.0
    return [(x, y) for x in (-half, half) for y in (-half, half)]


def _validate_geometry(
    *,
    size: float,
    source_pitch: float,
    source_dia: float,
    target_pitch: float,
    target_dia: float,
    pilot_dia: float,
    fillet: float,
) -> None:
    if fillet > min(size / 4.0, 12.0):
        raise ValueError("adapter_plate fillet_mm is too large for the requested plate")
    if pilot_dia / 2.0 + _MIN_LIGAMENT_MM >= size / 2.0:
        raise ValueError("adapter_plate center pilot leaves no bounded outer ligament")

    patterns = (
        ("source", source_pitch, source_dia),
        ("target", target_pitch, target_dia),
    )
    for label, pitch, diameter in patterns:
        edge_required = max(2.0 * diameter, 4.0)
        net_edge = size / 2.0 - pitch / 2.0 - diameter / 2.0
        if net_edge < edge_required:
            raise ValueError(
                f"adapter_plate {label} pattern is too close to the requested plate edge; "
                f"needs at least {edge_required:g} mm net edge distance"
            )
        center_distance = math.hypot(pitch / 2.0, pitch / 2.0)
        if center_distance - diameter / 2.0 - pilot_dia / 2.0 < _MIN_LIGAMENT_MM:
            raise ValueError(
                f"adapter_plate {label} pattern overlaps the center pilot ligament"
            )

    source_points = _pattern_points(source_pitch)
    target_points = _pattern_points(target_pitch)
    minimum_spacing = source_dia / 2.0 + target_dia / 2.0 + _MIN_LIGAMENT_MM
    if any(
        math.hypot(sx - tx, sy - ty) < minimum_spacing
        for sx, sy in source_points
        for tx, ty in target_points
    ):
        raise ValueError(
            "adapter_plate source and target hole patterns overlap the required ligament"
        )


def _brief_provenance(brief: DesignBrief, *parameters: str) -> dict[str, object]:
    return {
        "kind": "brief_parameters",
        "brief": brief.id,
        "parameters": list(parameters),
    }


def plan_adapter_plate_state(
    brief: DesignBrief,
) -> tuple[list[Entity], dict[str, JointStack]]:
    """Plan one bounded plate joining two provided mounting patterns.

    Every accepted brief parameter is consumed by canonical state.  Geometry is
    generated later by the shared controller from the resulting ``PartSpec`` and
    interfaces; this planner has no family-specific generation or artifact path.
    """

    if brief.product_family != "adapter_plate":
        raise ValueError(
            "plan_adapter_plate_state requires product_family='adapter_plate'"
        )
    process = infer_manufacturing_process(brief.text)
    unknown = sorted(set(brief.params) - _ALLOWED_PARAMS)
    if unknown:
        raise ValueError(
            f"adapter_plate has unsupported brief parameters: {unknown}; "
            f"allowed: {sorted(_ALLOWED_PARAMS)}"
        )

    size = _number(
        brief.params, "plate_size_mm", minimum=40.0, maximum=200.0
    )
    thickness = _number(
        brief.params, "plate_thickness_mm", minimum=0.1, maximum=20.0
    )
    source_pitch = _number(
        brief.params,
        "source_pitch_mm",
        minimum=10.0,
        maximum=100.0,
    )
    source_dia = _number(
        brief.params, "source_hole_dia_mm", minimum=3.2, maximum=3.55
    )
    target_pitch = _number(
        brief.params,
        "target_pitch_mm",
        minimum=10.0,
        maximum=100.0,
    )
    target_dia = _number(
        brief.params, "target_hole_dia_mm", minimum=3.2, maximum=3.55
    )
    pilot_dia = _number(
        brief.params, "center_bore_dia_mm", minimum=2.0, maximum=40.0
    )
    fillet = _number(brief.params, "fillet_mm", minimum=0.0, maximum=12.0)
    material = "PETG"

    _validate_geometry(
        size=size,
        source_pitch=source_pitch,
        source_dia=source_dia,
        target_pitch=target_pitch,
        target_dia=target_dia,
        pilot_dia=pilot_dia,
        fillet=fillet,
    )

    source_stack = JointStack(
        layers_mm=[thickness],
        thread_engagement_target_mm=_SOURCE_THREAD_ENGAGEMENT_MM,
    )
    target_stack = JointStack(
        layers_mm=[thickness],
        thread_engagement_target_mm=_TARGET_THREAD_ENGAGEMENT_MM,
    )
    source_screw_length = select_screw_length(source_stack, "M3")
    target_screw_length = select_screw_length(target_stack, "M3")
    if source_screw_length is None or target_screw_length is None:
        raise ValueError(
            "adapter_plate thickness has no supported M3 screw length for its joint stacks"
        )

    source_pattern = {
        "pattern": "rect",
        "nx": 2,
        "ny": 2,
        "dx_mm": source_pitch,
        "dy_mm": source_pitch,
    }
    target_pattern = {
        "pattern": "rect",
        "nx": 2,
        "ny": 2,
        "dx_mm": target_pitch,
        "dy_mm": target_pitch,
    }
    requirements = [
        "req-adapter-source-pattern",
        "req-adapter-target-pattern",
        "req-adapter-center-pilot",
        "req-adapter-solid",
        "req-adapter-envelope",
        "req-adapter-printable",
    ]
    components = [
        "cmp-source-mount",
        "cmp-adapter",
        "cmp-target-mount",
        "cmp-source-screws",
        "cmp-target-screws",
    ]
    entities: list[Entity] = [
        Project(
            id=brief.project,
            title=brief.text,
            created_at="2026-07-12T00:00:00Z",
            job_class="adapter_plate",
            requirements=requirements,
            components=components,
            assembly_root="asm-root",
        ),
        Requirement(
            id="req-adapter-source-pattern",
            kind="interface",
            text="Adapter must realize the requested source mounting pattern",
            params={
                "pitch_mm": source_pitch,
                "hole_dia_mm": source_dia,
                "provenance": _brief_provenance(
                    brief, "source_pitch_mm", "source_hole_dia_mm"
                ),
            },
            source="user",
            verified_by=["chk-interfaces-realized"],
            applies_to=["ifc-adapter-source-pattern"],
        ),
        Requirement(
            id="req-adapter-target-pattern",
            kind="interface",
            text="Adapter must realize the requested target mounting pattern",
            params={
                "pitch_mm": target_pitch,
                "hole_dia_mm": target_dia,
                "provenance": _brief_provenance(
                    brief, "target_pitch_mm", "target_hole_dia_mm"
                ),
            },
            source="user",
            verified_by=["chk-interfaces-realized"],
            applies_to=["ifc-adapter-target-pattern"],
        ),
        Requirement(
            id="req-adapter-center-pilot",
            kind="interface",
            text="Adapter must realize the requested center pilot",
            params={
                "diameter_mm": pilot_dia,
                "provenance": _brief_provenance(brief, "center_bore_dia_mm"),
            },
            source="user",
            verified_by=["chk-interfaces-realized"],
            applies_to=["ifc-adapter-center-pilot"],
        ),
        Requirement(
            id="req-adapter-solid",
            kind="manufacturing",
            text="Adapter must produce one valid measured solid",
            params={
                "provenance": _brief_provenance(
                    brief, "plate_size_mm", "plate_thickness_mm"
                )
            },
            source="user",
            verified_by=["chk-solid"],
            applies_to=["cmp-adapter"],
        ),
        Requirement(
            id="req-adapter-envelope",
            kind="geometric",
            text="Adapter must remain inside the requested plate envelope",
            params={
                "size_mm": size,
                "thickness_mm": thickness,
                "provenance": _brief_provenance(
                    brief, "plate_size_mm", "plate_thickness_mm", "fillet_mm"
                ),
            },
            source="user",
            verified_by=["chk-bbox"],
            applies_to=["cmp-adapter"],
        ),
        Requirement(
            id="req-adapter-printable",
            kind="manufacturing",
            text="Adapter must meet the measured FDM wall-thickness contract",
            params={
                "process": "FDM",
                "material": material,
                "provenance": {
                    "kind": "planner_policy",
                    "policy": "adapter_plate_v1",
                    "material": material,
                    "brief": brief.id,
                    "parameters": ["plate_thickness_mm"],
                },
            },
            source="user",
            verified_by=["chk-wall-thickness"],
            applies_to=["cmp-adapter"],
        ),
        Frame(id="frm-world", name="world"),
        Frame(
            id="frm-source-mount",
            name="source mounting face",
            parent="frm-world",
            datum_note="origin at source mounting-pattern center, Z out of face",
        ),
        Frame(
            id="frm-adapter",
            name="adapter plate",
            parent="frm-world",
            transform_to_parent="xf-adapter",
            datum_note="origin at adapter bottom center, right-handed Z up",
        ),
        Frame(
            id="frm-target-mount",
            name="target mounting face",
            parent="frm-world",
            transform_to_parent="xf-target-mount",
            datum_note="origin at target mounting-pattern center, Z out of face",
        ),
        Transform(id="xf-adapter", solved=False),
        Transform(id="xf-target-mount", solved=False),
        Component(
            id="cmp-source-mount",
            name="source mounting face (provided by user)",
            kind="reference",
            frame="frm-source-mount",
            source={
                "provenance": _brief_provenance(
                    brief, "source_pitch_mm", "source_hole_dia_mm"
                )
            },
            geometry=GeometryRef(kind="none"),
            interfaces=["ifc-source-pattern"],
        ),
        Component(
            id="cmp-adapter",
            name="generated adapter plate",
            kind="generated",
            frame="frm-adapter",
            source={
                "provenance": _brief_provenance(brief, *sorted(_ALLOWED_PARAMS))
            },
            geometry=GeometryRef(kind="none"),
            interfaces=[
                "ifc-adapter-source-pattern",
                "ifc-adapter-target-pattern",
                "ifc-adapter-center-pilot",
            ],
            material=material,
        ),
        Component(
            id="cmp-target-mount",
            name="target mounting face (provided by user)",
            kind="reference",
            frame="frm-target-mount",
            source={
                "provenance": _brief_provenance(
                    brief, "target_pitch_mm", "target_hole_dia_mm"
                )
            },
            geometry=GeometryRef(kind="none"),
            interfaces=["ifc-target-pattern"],
        ),
        Interface(
            id="ifc-source-pattern",
            component="cmp-source-mount",
            kind="hole_pattern",
            frame="frm-source-mount",
            stable_key=f"{brief.id}/source-mount-pattern",
            spec={
                **source_pattern,
                "hole_dia_mm": 3.0,
                "depth_mm": _SOURCE_THREAD_ENGAGEMENT_MM,
                "thread": "M3",
                "origin_in_frame": [0.0, 0.0, 0.0],
                "normal": [0.0, 0.0, 1.0],
            },
        ),
        Interface(
            id="ifc-adapter-source-pattern",
            component="cmp-adapter",
            kind="hole_pattern",
            frame="frm-adapter",
            stable_key=f"{brief.id}/adapter-source-pattern",
            spec={
                **source_pattern,
                "hole_dia_mm": source_dia,
                "depth_mm": "thru",
                "origin_in_frame": [0.0, 0.0, 0.0],
                "normal": [0.0, 0.0, -1.0],
            },
        ),
        Interface(
            id="ifc-adapter-target-pattern",
            component="cmp-adapter",
            kind="hole_pattern",
            frame="frm-adapter",
            stable_key=f"{brief.id}/adapter-target-pattern",
            spec={
                **target_pattern,
                "hole_dia_mm": target_dia,
                "depth_mm": "thru",
                "origin_in_frame": [0.0, 0.0, thickness],
                "normal": [0.0, 0.0, 1.0],
            },
        ),
        Interface(
            id="ifc-adapter-center-pilot",
            component="cmp-adapter",
            kind="hole_pattern",
            frame="frm-adapter",
            stable_key=f"{brief.id}/adapter-center-pilot",
            spec={
                "pattern": "rect",
                "nx": 1,
                "ny": 1,
                "dx_mm": 0.0,
                "dy_mm": 0.0,
                "hole_dia_mm": pilot_dia,
                "depth_mm": "thru",
                "origin_in_frame": [0.0, 0.0, thickness / 2.0],
                "normal": [0.0, 0.0, 1.0],
            },
        ),
        Interface(
            id="ifc-target-pattern",
            component="cmp-target-mount",
            kind="hole_pattern",
            frame="frm-target-mount",
            stable_key=f"{brief.id}/target-mount-pattern",
            spec={
                **target_pattern,
                "hole_dia_mm": 3.0,
                "depth_mm": _TARGET_THREAD_ENGAGEMENT_MM,
                "thread": "M3",
                "origin_in_frame": [0.0, 0.0, 0.0],
                "normal": [0.0, 0.0, -1.0],
            },
        ),
        Mate(
            id="mate-adapter-to-source",
            kind="hole_pattern_align",
            a=MateSide(
                component="cmp-source-mount", interface="ifc-source-pattern"
            ),
            b=MateSide(
                component="cmp-adapter", interface="ifc-adapter-source-pattern"
            ),
            params={"offset_mm": 0.0},
        ),
        Mate(
            id="mate-target-to-adapter",
            kind="hole_pattern_align",
            a=MateSide(
                component="cmp-adapter", interface="ifc-adapter-target-pattern"
            ),
            b=MateSide(
                component="cmp-target-mount", interface="ifc-target-pattern"
            ),
            params={"offset_mm": 0.0},
        ),
        PartSpec(
            id="spec-adapter",
            component="cmp-adapter",
            description="Plate joining the requested source and target mounting patterns",
            must_satisfy_interfaces=[
                "ifc-adapter-source-pattern",
                "ifc-adapter-target-pattern",
                "ifc-adapter-center-pilot",
            ],
            template="plate",
            parameters={
                "size_mm": size,
                "thickness_mm": thickness,
                "fillet_mm": fillet,
            },
            envelope_bbox_mm=Envelope(
                min=(-size / 2.0, -size / 2.0, -0.1),
                max=(size / 2.0, size / 2.0, thickness + 0.1),
            ),
            material=material,
            process=process.process,
            process_source=process.status,
            process_evidence=list(process.evidence),
            cad_backend="cadquery",
            postconditions=[
                "chk-solid",
                "chk-interfaces-realized",
                "chk-wall-thickness",
                "chk-bbox",
            ],
        ),
        Component(
            id="cmp-source-screws",
            name="source-side mounting screws",
            kind="fastener",
            source={"standard": "ISO 4762", "provenance": "planner_policy"},
            fastener=FastenerSpec(
                standard="ISO 4762",
                thread="M3",
                length_mm=source_screw_length,
                head="cap",
                head_dia_mm=5.5,
                head_h_mm=3.0,
                qty=4,
                joins=["cmp-adapter", "cmp-source-mount"],
                through_interfaces=["ifc-adapter-source-pattern"],
                nut_or_thread={
                    "kind": "tapped_hole",
                    "spec": "M3 thread supplied by source mounting face",
                    "at_interface": "ifc-source-pattern",
                },
                joint_stack=JointStackEvidence(
                    layers_mm=list(source_stack.layers_mm),
                    thread_engagement_target_mm=(
                        source_stack.thread_engagement_target_mm
                    ),
                    layer_entities=["spec-adapter"],
                    thread_target="ifc-source-pattern",
                ),
            ),
        ),
        Component(
            id="cmp-target-screws",
            name="target-side mounting screws",
            kind="fastener",
            source={"standard": "ISO 4762", "provenance": "planner_policy"},
            fastener=FastenerSpec(
                standard="ISO 4762",
                thread="M3",
                length_mm=target_screw_length,
                head="cap",
                head_dia_mm=5.5,
                head_h_mm=3.0,
                qty=4,
                joins=["cmp-adapter", "cmp-target-mount"],
                through_interfaces=["ifc-adapter-target-pattern"],
                nut_or_thread={
                    "kind": "tapped_hole",
                    "spec": "M3 thread supplied by target mounting face",
                    "at_interface": "ifc-target-pattern",
                },
                joint_stack=JointStackEvidence(
                    layers_mm=list(target_stack.layers_mm),
                    thread_engagement_target_mm=(
                        target_stack.thread_engagement_target_mm
                    ),
                    layer_entities=["spec-adapter"],
                    thread_target="ifc-target-pattern",
                ),
            ),
        ),
        AssemblyNode(
            id="asm-root",
            name="adapter plate assembly",
            children=[
                ChildRef(node="cmp-source-mount", frame="frm-source-mount"),
                ChildRef(node="cmp-adapter", frame="frm-adapter"),
                ChildRef(node="cmp-target-mount", frame="frm-target-mount"),
            ],
            mates=["mate-adapter-to-source", "mate-target-to-adapter"],
        ),
    ]
    return entities, {
        "cmp-source-screws": source_stack,
        "cmp-target-screws": target_stack,
    }
