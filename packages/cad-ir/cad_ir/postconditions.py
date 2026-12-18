"""Postconditions derived from IR features — the machine-checkable statement of
design intent. Written as a sidecar JSON next to each generated part; the
cad-runner turns probe-type postconditions into geometry probes; the validator
asserts every postcondition has a satisfied probe/fact.

This is the mechanism that catches "boolean succeeded but design intent failed":
postconditions come from the IR (intent), never from the produced geometry.
"""

from __future__ import annotations

from typing import Any

from .model import BASE_KINDS, PartIR


def derive_postconditions(ir: PartIR) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    base = ir.base()
    thickness = getattr(base, "thickness_mm", None) or getattr(base, "height_mm", 0.0)

    for f in ir.features:
        if f.kind == "hole":
            z_mid = thickness / 2.0
            out.append({
                "kind": "bore_clear", "feature": f.id, "interface": f.provenance.interface,
                "origin": [f.position[0], f.position[1], z_mid], "axis": list(f.axis),
                "dia_mm": f.dia_mm,
            })
            out.append({
                "kind": "hole_wall", "feature": f.id, "interface": f.provenance.interface,
                "origin": [f.position[0], f.position[1], z_mid], "axis": list(f.axis),
                "dia_mm": f.dia_mm,
            })
        elif f.kind == "boss":
            if f.bore_dia_mm:
                # boss bore must be clear along its own height
                base_h = getattr(base, "floor_mm", thickness)
                z_mid = base_h + f.height_mm / 2.0
                out.append({
                    "kind": "bore_clear", "feature": f.id, "interface": f.provenance.interface,
                    "origin": [f.position[0], f.position[1], z_mid], "axis": [0, 0, 1],
                    "dia_mm": f.bore_dia_mm,
                })
            out.append({
                "kind": "material_present", "feature": f.id, "interface": f.provenance.interface,
                "origin": [f.position[0] + f.od_mm / 2 * 0.7, f.position[1],
                           (getattr(base, "floor_mm", thickness)) + f.height_mm * 0.5],
                "note": "boss wall material",
            })
        elif f.kind == "cutout":
            required_width = f.required_width_mm or f.width_mm
            required_height = f.required_height_mm or f.height_mm
            wall_margin = getattr(base, "wall_mm", None)
            if wall_margin is None:
                raise ValueError(f"cutout {f.id} requires base_box wall geometry")
            out.append({
                "kind": "cutout_open", "feature": f.id, "interface": f.provenance.interface,
                "wall": f.wall, "center_u_mm": f.center_u_mm, "center_z_mm": f.center_z_mm,
                "width_mm": f.width_mm, "height_mm": f.height_mm,
                "required_width_mm": required_width,
                "required_height_mm": required_height,
                "min_material_margin_mm": wall_margin,
            })
        elif f.kind == "vent_pattern":
            wall_margin = getattr(base, "wall_mm", None)
            if wall_margin is None:
                raise ValueError(f"vent pattern {f.id} requires base_box wall geometry")
            out.append({
                "kind": "vent_pattern_open",
                "feature": f.id,
                "interface": f.provenance.interface,
                "requirement": f.provenance.requirement,
                "wall": f.wall,
                "count": f.count,
                "slot_width_mm": f.slot_width_mm,
                "slot_height_mm": f.slot_height_mm,
                "spacing_mm": f.spacing_mm,
                "center_u_mm": f.center_u_mm,
                "center_z_mm": f.center_z_mm,
                "min_ligament_mm": f.min_ligament_mm,
                "target_open_area_mm2": f.target_open_area_mm2,
                "corner_radius_mm": f.corner_radius_mm,
                "slots": [slot.model_dump(mode="json") for slot in f.slots],
                "protected_zones": [
                    zone.model_dump(mode="json") for zone in f.protected_zones
                ],
                "keepout_evidence": f.keepout_evidence,
            })
        elif f.kind == "clearance_zone":
            out.append({
                "kind": "zone_clear", "feature": f.id, "interface": f.provenance.interface,
                "min": list(f.min_corner), "max": list(f.max_corner),
            })
        elif f.kind in BASE_KINDS:
            out.append({
                "kind": "solid_valid", "feature": f.id,
                "expected_solids": 1,
            })
    return out


def probes_from_postconditions(
    postconds: list[dict[str, Any]],
    base_box: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Translate probe-type postconditions into cad-runner hole probes.

    Probe id convention: '<interface-id>-<n>' when interface-bound (validator
    matches by prefix), else '<feature-id>'.

    Emits probes for:
    - bore_clear  → cylinder clearance probe (kind "bore_clear", all legacy keys kept)
    - zone_clear  → AABB probe (kind "zone_clear", "id", "min", "max")
    - cutout_open → opening window box probe (kind "cutout_open", full geometry)
    - vent_pattern_open → executed wall pattern probe (kind "vent_pattern")
    - material_present → 1 mm cube presence probe (kind "material_present", "id", "origin")
    """
    probes = []
    counters: dict[str, int] = {}

    def _pid(pc: dict[str, Any]) -> str:
        ifc = pc.get("interface")
        if ifc:
            n = counters.get(ifc, 0)
            counters[ifc] = n + 1
            return f"{ifc}-{n}"
        return pc["feature"]

    for pc in postconds:
        kind = pc["kind"]

        if kind == "bore_clear":
            pid = _pid(pc)
            probes.append({
                "id": pid,
                "kind": "bore_clear",
                "origin": pc["origin"],
                "axis": pc["axis"],
                "dia_mm": pc["dia_mm"],
                "thru": True,
            })

        elif kind == "zone_clear":
            pid = _pid(pc)
            probes.append({
                "id": pid,
                "kind": "zone_clear",
                "min": pc["min"],
                "max": pc["max"],
            })

        elif kind == "cutout_open":
            pid = _pid(pc)
            required_wall_fields = (
                "size_x_mm",
                "size_y_mm",
                "height_mm",
                "floor_mm",
                "wall_mm",
            )
            if not isinstance(base_box, dict):
                raise ValueError(
                    f"cutout_open {pc['feature']} requires complete base_box wall geometry"
                )
            missing = [key for key in required_wall_fields if base_box.get(key) is None]
            if missing:
                raise ValueError(
                    f"cutout_open {pc['feature']} missing base_box wall fields {missing}"
                )
            wall_ref = {key: float(base_box[key]) for key in required_wall_fields}
            if any(value <= 0 for value in wall_ref.values()):
                raise ValueError(
                    f"cutout_open {pc['feature']} requires positive base_box wall geometry"
                )
            probe: dict[str, Any] = {
                "id": pid,
                "kind": "cutout_open",
                "wall": pc["wall"],
                "center_u_mm": pc["center_u_mm"],
                "center_z_mm": pc["center_z_mm"],
                # Probe the independent required opening, not merely the
                # editable dimensions used to generate the cutout.
                "width_mm": pc.get("required_width_mm", pc["width_mm"]),
                "height_mm": pc.get("required_height_mm", pc["height_mm"]),
                "actual_width_mm": pc["width_mm"],
                "actual_height_mm": pc["height_mm"],
                "min_material_margin_mm": pc["min_material_margin_mm"],
                "planned_width_mm": pc["width_mm"],
                "planned_height_mm": pc["height_mm"],
                "wall_ref": wall_ref,
            }
            probes.append(probe)

        elif kind == "vent_pattern_open":
            pid = _pid(pc)
            required_wall_fields = (
                "size_x_mm",
                "size_y_mm",
                "height_mm",
                "floor_mm",
                "wall_mm",
            )
            if not isinstance(base_box, dict):
                raise ValueError(
                    f"vent_pattern_open {pc['feature']} requires complete base_box wall geometry"
                )
            missing = [key for key in required_wall_fields if base_box.get(key) is None]
            if missing:
                raise ValueError(
                    f"vent_pattern_open {pc['feature']} missing base_box wall fields {missing}"
                )
            wall_ref = {key: float(base_box[key]) for key in required_wall_fields}
            if any(value <= 0 for value in wall_ref.values()):
                raise ValueError(
                    f"vent_pattern_open {pc['feature']} requires positive base_box wall geometry"
                )
            wall_ref["rim_bottom_z_mm"] = wall_ref["height_mm"] - wall_ref["wall_mm"]
            if wall_ref["rim_bottom_z_mm"] <= wall_ref["floor_mm"]:
                raise ValueError(
                    f"vent_pattern_open {pc['feature']} has no usable wall below the lid rim"
                )
            probes.append({
                "id": pid,
                "kind": "vent_pattern",
                "feature": pc["feature"],
                "interface": pc.get("interface"),
                "requirement": pc.get("requirement"),
                "wall": pc["wall"],
                "count": pc["count"],
                "slot_width_mm": pc["slot_width_mm"],
                "slot_height_mm": pc["slot_height_mm"],
                "spacing_mm": pc["spacing_mm"],
                "center_u_mm": pc["center_u_mm"],
                "center_z_mm": pc["center_z_mm"],
                "min_ligament_mm": pc["min_ligament_mm"],
                "target_open_area_mm2": pc["target_open_area_mm2"],
                "corner_radius_mm": pc.get("corner_radius_mm", 0.0),
                "slots": pc["slots"],
                "protected_zones": pc["protected_zones"],
                "keepout_evidence": pc["keepout_evidence"],
                "wall_ref": wall_ref,
            })

        elif kind == "material_present":
            # Use the feature id directly rather than the shared per-interface counter:
            # material_present probes share an interface with bore_clear probes (e.g. a
            # boss's bore + wall check), and consumers that match probes by interface-id
            # prefix (chk-interfaces-realized) expect every such match to be a bore/wall
            # probe. Keying off the feature id keeps this probe out of that prefix match
            # while still resolving via the feature-id fallback in postcondition matching.
            pid = pc["feature"]
            probes.append({
                "id": pid,
                "kind": "material_present",
                "origin": pc["origin"],
            })

    return probes
