"""Build PartIR from design state (PartSpec + its interfaces) — template-driven.

The template (plate / enclosure_base / enclosure_lid) is declared on the
PartSpec (`parameters["template"]` or inferred). Feature positions come from
interface pattern specs via the shared expander — there is exactly one source
of hole positions in the engine.
"""

from __future__ import annotations

import math

from assembly_graph.patterns import expand_pattern
from common.errors import GenerationError
from design_state import Interface, PartSpec

from .model import (
    BaseBox,
    BaseLBracket,
    BasePlate,
    Boss,
    Cutout,
    Hole,
    ManufacturingIntent,
    PartIR,
    Provenance,
    VentPattern,
    VentProtectedZone,
    VentSlot,
)


def _hole_features(ifc: Interface, from_face: str = "top") -> list[Hole]:
    s = ifc.spec
    if "hole_dia_mm" not in s:
        return []
    return [
        Hole(
            id=f"hole-{ifc.id}-{i}",
            provenance=Provenance(interface=ifc.id),
            position=(x, y), dia_mm=float(s["hole_dia_mm"]),
            depth="thru" if s.get("depth_mm", "thru") == "thru" else float(s["depth_mm"]),
            from_face=from_face,
        )
        for i, (x, y) in enumerate(expand_pattern(s))
    ]


def _hole_features_bracket(ifc: Interface, leg: str) -> list[Hole]:
    """Holes for L-bracket interfaces.

    - leg="a": top face of horizontal leg, axis [0,0,1], position = (x, y) from expand_pattern.
    - leg="b": outer face of vertical leg (+X), axis [1,0,0], position = (u_mm, z_mm) from
      expand_pattern; u maps to Y in part-local coords, z maps to Z.
    """
    s = ifc.spec
    if "hole_dia_mm" not in s:
        return []
    positions = expand_pattern(s)
    holes: list[Hole] = []
    for i, (u, v) in enumerate(positions):
        if leg == "a":
            pos: tuple[float, float] = (float(u), float(v))
            axis: tuple[float, float, float] = (0.0, 0.0, 1.0)
        else:  # leg == "b"
            # (u, v) = (u_mm along Y, z_mm height); emitted on vertical face
            pos = (float(u), float(v))
            axis = (1.0, 0.0, 0.0)
        holes.append(
            Hole(
                id=f"hole-{ifc.id}-{i}",
                provenance=Provenance(interface=ifc.id),
                position=pos,
                axis=axis,
                dia_mm=float(s["hole_dia_mm"]),
                depth="thru" if s.get("depth_mm", "thru") == "thru" else float(s["depth_mm"]),
                from_face="top" if leg == "a" else "top",
            )
        )
    return holes


def _boss_features(ifc: Interface, default_od: float, floor_mm: float) -> list[Boss]:
    """Boss geometry from the interface contract: the boss face must sit at the
    interface plane, so height defaults to origin_z - floor unless the spec
    overrides with boss_height_mm."""
    s = ifc.spec
    origin_z = float(s.get("origin_in_frame", [0, 0, 0])[2])
    height = float(s.get("boss_height_mm") or max(origin_z - floor_mm, 0.0))
    od = float(s.get("boss_od_mm", default_od))
    return [
        Boss(
            id=f"boss-{ifc.id}-{i}",
            provenance=Provenance(interface=ifc.id),
            position=(x, y), od_mm=od, height_mm=height,
            bore_dia_mm=float(s["hole_dia_mm"]) if "hole_dia_mm" in s else None,
        )
        for i, (x, y) in enumerate(expand_pattern(s))
    ]


def _connector_cutout_feature(ifc: Interface) -> Cutout:
    """Build one wall cutout from a canonical connector Interface contract."""
    cutout = ifc.spec.get("cutout")
    required = ifc.spec.get("required_opening")
    if not isinstance(cutout, dict) or not isinstance(required, dict):
        raise GenerationError(
            f"{ifc.id}: connector_keepout requires cutout and required_opening objects"
        )
    required_keys = ("wall", "center_u_mm", "center_z_mm", "width_mm", "height_mm")
    missing = [key for key in required_keys if key not in cutout]
    if missing:
        raise GenerationError(f"{ifc.id}: connector cutout missing fields {missing}")
    missing_required = [key for key in ("width_mm", "height_mm") if key not in required]
    if missing_required:
        raise GenerationError(
            f"{ifc.id}: connector required opening missing fields {missing_required}"
        )
    return Cutout(
        id=f"cutout-{ifc.id}",
        provenance=Provenance(
            interface=ifc.id,
            requirement=ifc.spec.get("requirement"),
        ),
        wall=cutout["wall"],
        center_u_mm=cutout["center_u_mm"],
        center_z_mm=cutout["center_z_mm"],
        width_mm=cutout["width_mm"],
        height_mm=cutout["height_mm"],
        corner_radius_mm=cutout.get("corner_radius_mm", 0.0),
        required_width_mm=required["width_mm"],
        required_height_mm=required["height_mm"],
    )


def _vent_pattern_feature(ifc: Interface) -> VentPattern:
    """Build one immutable row of wall-local ventilation slots."""
    s = ifc.spec
    required = (
        "wall",
        "count",
        "slot_width_mm",
        "slot_height_mm",
        "spacing_mm",
        "center_u_mm",
        "center_z_mm",
        "min_ligament_mm",
        "target_open_area_mm2",
        "slots",
        "protected_zones",
        "keepout_evidence",
        "requirement",
    )
    missing = [key for key in required if key not in s]
    if missing:
        raise GenerationError(f"{ifc.id}: vent_slots missing fields {missing}")
    requirement = s["requirement"]
    if not isinstance(requirement, str) or not requirement.strip():
        raise GenerationError(f"{ifc.id}: vent_slots requirement must be a non-empty id")

    raw_count = s["count"]
    if isinstance(raw_count, bool):
        raise GenerationError(f"{ifc.id}: vent slot count must be a positive integer")
    try:
        count = int(raw_count)
    except (TypeError, ValueError, OverflowError) as exc:
        raise GenerationError(
            f"{ifc.id}: vent slot count must be a positive integer"
        ) from exc
    if count <= 0 or float(raw_count) != count:
        raise GenerationError(f"{ifc.id}: vent slot count must be a positive integer")

    try:
        width = float(s["slot_width_mm"])
        height = float(s["slot_height_mm"])
        spacing = float(s["spacing_mm"])
        center_u = float(s["center_u_mm"])
        center_z = float(s["center_z_mm"])
        min_ligament = float(s["min_ligament_mm"])
        target_area = float(s["target_open_area_mm2"])
    except (TypeError, ValueError, OverflowError) as exc:
        raise GenerationError(f"{ifc.id}: vent slot dimensions must be numeric") from exc
    if not all(
        math.isfinite(value)
        for value in (
            width,
            height,
            spacing,
            center_u,
            center_z,
            min_ligament,
            target_area,
        )
    ):
        raise GenerationError(f"{ifc.id}: vent slot dimensions must be finite")
    if width <= 0 or height <= 0 or spacing < 0 or min_ligament <= 0 or target_area <= 0:
        raise GenerationError(
            f"{ifc.id}: vent dimensions, ligament, and target area must be positive "
            "(spacing may be zero)"
        )

    raw_zones = s["protected_zones"]
    if not isinstance(raw_zones, list):
        raise GenerationError(f"{ifc.id}: protected_zones must be a list")
    zones: list[VentProtectedZone] = []
    zone_fields = (
        "center_u_mm",
        "center_z_mm",
        "width_mm",
        "height_mm",
        "require_material",
    )
    for i, raw_zone in enumerate(raw_zones):
        if not isinstance(raw_zone, dict):
            raise GenerationError(f"{ifc.id}: protected_zones[{i}] must be an object")
        missing_zone = [key for key in zone_fields if key not in raw_zone]
        if missing_zone:
            raise GenerationError(
                f"{ifc.id}: protected_zones[{i}] missing fields {missing_zone}"
            )
        try:
            zone_center_u = float(raw_zone["center_u_mm"])
            zone_center_z = float(raw_zone["center_z_mm"])
            zone_width = float(raw_zone["width_mm"])
            zone_height = float(raw_zone["height_mm"])
        except (TypeError, ValueError, OverflowError) as exc:
            raise GenerationError(
                f"{ifc.id}: protected_zones[{i}] dimensions must be numeric"
            ) from exc
        if (
            not all(
                math.isfinite(value)
                for value in (zone_center_u, zone_center_z, zone_width, zone_height)
            )
            or zone_width <= 0
            or zone_height <= 0
        ):
            raise GenerationError(
                f"{ifc.id}: protected_zones[{i}] requires finite, positive dimensions"
            )
        zones.append(
            VentProtectedZone(
                id=str(raw_zone.get("id") or f"vent-zone-{ifc.id}-{i}"),
                center_u_mm=zone_center_u,
                center_z_mm=zone_center_z,
                width_mm=zone_width,
                height_mm=zone_height,
                require_material=raw_zone["require_material"],
                note=str(raw_zone.get("note", "")),
            )
        )

    keepout_evidence = s["keepout_evidence"]
    if not isinstance(keepout_evidence, dict):
        raise GenerationError(f"{ifc.id}: keepout_evidence must be an object")
    required_keepout = (
        "method",
        "selected_wall",
        "evaluated_zone_ids",
        "zones_reaching_wall",
        "collisions",
        "status",
    )
    missing_keepout = [key for key in required_keepout if key not in keepout_evidence]
    if missing_keepout:
        raise GenerationError(
            f"{ifc.id}: keepout_evidence missing fields {missing_keepout}"
        )
    if (
        keepout_evidence["selected_wall"] != s["wall"]
        or keepout_evidence["status"] != "pass"
        or keepout_evidence["collisions"] != []
        or not isinstance(keepout_evidence["evaluated_zone_ids"], list)
        or not keepout_evidence["evaluated_zone_ids"]
        or not isinstance(keepout_evidence["zones_reaching_wall"], list)
        or set(keepout_evidence["zones_reaching_wall"]) != {zone.id for zone in zones}
    ):
        raise GenerationError(
            f"{ifc.id}: keepout_evidence is incomplete or inconsistent with protected_zones"
        )

    raw_slots = s["slots"]
    if not isinstance(raw_slots, list) or len(raw_slots) != count:
        raise GenerationError(
            f"{ifc.id}: slots must contain exactly {count} immutable records"
        )
    total_width = count * width + (count - 1) * spacing
    first_center = center_u - total_width / 2.0 + width / 2.0
    slots: list[VentSlot] = []
    seen_slot_ids: set[str] = set()
    for i, raw_slot in enumerate(raw_slots):
        if not isinstance(raw_slot, dict):
            raise GenerationError(f"{ifc.id}: slots[{i}] must be an object")
        required_slot = (
            "id",
            "center_u_mm",
            "center_z_mm",
            "width_mm",
            "height_mm",
            "corner_radius_mm",
        )
        missing_slot = [key for key in required_slot if key not in raw_slot]
        if missing_slot:
            raise GenerationError(f"{ifc.id}: slots[{i}] missing fields {missing_slot}")
        slot_id = raw_slot["id"]
        expected_id = f"vent-slot-{ifc.id}-{i}"
        if (
            not isinstance(slot_id, str)
            or slot_id in seen_slot_ids
            or slot_id != expected_id
        ):
            raise GenerationError(
                f"{ifc.id}: slots[{i}].id must be the unique stable id {expected_id!r}"
            )
        seen_slot_ids.add(slot_id)
        try:
            slot = VentSlot(
                id=slot_id,
                center_u_mm=float(raw_slot["center_u_mm"]),
                center_z_mm=float(raw_slot["center_z_mm"]),
                width_mm=float(raw_slot["width_mm"]),
                height_mm=float(raw_slot["height_mm"]),
                corner_radius_mm=float(raw_slot["corner_radius_mm"]),
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise GenerationError(
                f"{ifc.id}: slots[{i}] has invalid numeric geometry"
            ) from exc
        expected_center = first_center + i * (width + spacing)
        if not all(
            math.isfinite(value)
            for value in (
                slot.center_u_mm,
                slot.center_z_mm,
                slot.width_mm,
                slot.height_mm,
            )
        ) or any(
            abs(actual - expected) > 1e-7
            for actual, expected in (
                (slot.center_u_mm, expected_center),
                (slot.center_z_mm, center_z),
                (slot.width_mm, width),
                (slot.height_mm, height),
            )
        ):
            raise GenerationError(
                f"{ifc.id}: slots[{i}] does not match the canonical vent pattern"
            )
        slots.append(slot)
    return VentPattern(
        id=f"vent-pattern-{ifc.id}",
        provenance=Provenance(
            interface=ifc.id,
            requirement=requirement,
        ),
        wall=s["wall"],
        count=count,
        slot_width_mm=width,
        slot_height_mm=height,
        spacing_mm=spacing,
        center_u_mm=center_u,
        center_z_mm=center_z,
        min_ligament_mm=min_ligament,
        target_open_area_mm2=target_area,
        corner_radius_mm=0.0,
        slots=slots,
        protected_zones=zones,
        keepout_evidence=keepout_evidence,
    )


def build_part_ir(spec: PartSpec, interfaces: dict[str, Interface]) -> PartIR:
    template = spec.template or spec.parameters.get("template") or _infer_template(spec)
    p = spec.parameters
    ifcs = [interfaces[i] for i in spec.must_satisfy_interfaces if i in interfaces]
    missing = [i for i in spec.must_satisfy_interfaces if i not in interfaces]
    if missing:
        raise GenerationError(f"{spec.id}: unknown interfaces {missing}")

    mfg = ManufacturingIntent(process=spec.process, material=spec.material)

    if template == "plate":
        features = [BasePlate(
            id="base", size_x_mm=p["size_mm"] if "size_mm" in p else p["size_x_mm"],
            size_y_mm=p["size_mm"] if "size_mm" in p else p["size_y_mm"],
            thickness_mm=p["thickness_mm"], corner_fillet_mm=p.get("fillet_mm", 0.0),
        )]
        for ifc in ifcs:
            features += _hole_features(ifc)
        if p.get("center_bore_dia_mm"):
            features.append(Hole(id="hole-center-bore", position=(0.0, 0.0),
                                 dia_mm=p["center_bore_dia_mm"],
                                 provenance=Provenance(note="center pilot bore")))
    elif template == "enclosure_base":
        features = [BaseBox(
            id="base", size_x_mm=p["size_x_mm"], size_y_mm=p["size_y_mm"],
            height_mm=p["height_mm"], wall_mm=p["wall_mm"], floor_mm=p["floor_mm"],
            corner_fillet_mm=p.get("fillet_mm", 0.0),
        )]
        for ifc in ifcs:
            if ifc.kind == "boss_pattern":
                features += _boss_features(ifc, default_od=p.get("boss_od_mm", 7.0),
                                           floor_mm=p["floor_mm"])
            elif ifc.kind == "slot" and ifc.spec.get("pattern_kind") == "vent_slots":
                features.append(_vent_pattern_feature(ifc))
            elif ifc.kind == "connector_keepout":
                features.append(_connector_cutout_feature(ifc))
            else:
                features += _hole_features(ifc)
        for i, c in enumerate(p.get("cutouts", []) if isinstance(p.get("cutouts"), list) else []):
            features.append(Cutout(id=f"cutout-{i}", **c))
    elif template == "enclosure_lid":
        features = [BasePlate(
            id="base", size_x_mm=p["size_x_mm"], size_y_mm=p["size_y_mm"],
            thickness_mm=p["thickness_mm"], corner_fillet_mm=p.get("fillet_mm", 0.0),
        )]
        for ifc in ifcs:
            features += _hole_features(ifc)
    elif template == "bracket":
        features: list = [BaseLBracket(
            id="base",
            leg_a_mm=float(p["leg_a_mm"]),
            leg_b_mm=float(p["leg_b_mm"]),
            width_mm=float(p["width_mm"]),
            thickness_mm=float(p["thickness_mm"]),
            gusset=bool(p.get("gusset", False)),
            fillet_mm=float(p.get("fillet_mm", 0.0)),
        )]
        for ifc in ifcs:
            leg = ifc.spec.get("leg", "a")
            if leg not in ("a", "b"):
                raise GenerationError(
                    f"{spec.id}/{ifc.id}: bracket interface 'leg' must be 'a' or 'b', got {leg!r}"
                )
            features += _hole_features_bracket(ifc, leg)
    else:
        raise GenerationError(f"{spec.id}: unknown template {template!r}")

    envelope = (tuple(spec.envelope_bbox_mm.min), tuple(spec.envelope_bbox_mm.max)) \
        if spec.envelope_bbox_mm else (None, None)
    return PartIR(
        part_id=spec.component, spec_id=spec.id, name=spec.description, frame="local",
        features=features, must_satisfy_interfaces=list(spec.must_satisfy_interfaces),
        envelope_min=envelope[0], envelope_max=envelope[1], manufacturing=mfg,
    ).canonical()


def _infer_template(spec: PartSpec) -> str:
    p = spec.parameters
    if "wall_mm" in p and "floor_mm" in p:
        return "enclosure_base"
    return "plate"
