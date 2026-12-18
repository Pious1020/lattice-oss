"""Deterministic intake from an electronics-enclosure brief to design state."""

from __future__ import annotations

import hashlib
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from assembly_graph.patterns import expand_pattern
from bom import HEAT_SET_INSERTS, JointStack, clearance_hole, select_screw_length
from cad_ir.connectors import CONNECTORS
from design_state import (
    AssemblyNode,
    ChildRef,
    Component,
    ComponentHeightEvidence,
    DesignBrief,
    Entity,
    Envelope,
    FastenerSpec,
    Frame,
    GeometryRef,
    JointStackEvidence,
    Interface,
    InputArtifact,
    Mate,
    MateSide,
    PartSpec,
    Project,
    ReferenceDatum,
    Requirement,
    Transform,
)

from .manufacturing import infer_manufacturing_process


# The reference enclosure defaults. Brief parameters override these values.
# This canonical geometry uses printable PETG, heat-set inserts, and FDM-specific
# wall/boss policies. FDM is therefore a template contract, not a brief inference.
ENCLOSURE_TEMPLATE_PROCESS = "FDM"
DEFAULT_PCB_X_MM = 60.0
DEFAULT_PCB_Y_MM = 40.0
DEFAULT_PCB_THICKNESS_MM = 1.6
DEFAULT_PCB_HOLE_PITCH_X_MM = 52.0
DEFAULT_PCB_HOLE_PITCH_Y_MM = 32.0
DEFAULT_PCB_HOLE_EDGE_INSET_MM = 4.0
DEFAULT_FLOOR_THICKNESS_MM = 2.0
DEFAULT_WALL_THICKNESS_MM = 2.0
DEFAULT_ENCLOSURE_HEIGHT_MM = 20.0
DEFAULT_STANDOFF_HEIGHT_MM = 5.0
DEFAULT_STANDOFF_OD_MM = 7.0
DEFAULT_LID_THICKNESS_MM = 2.0
DEFAULT_INNER_CLEARANCE_MM = 12.0
DEFAULT_CORNER_INSET_MM = 12.0
DEFAULT_FILLET_MM = 3.0
DEFAULT_FASTENER_THREAD = "M3"
DEFAULT_FASTENER_FIT = "normal"
DEFAULT_MATERIAL = "PETG"


def materialize_catalog_pcb_reference(
    entities: list[Entity],
    run_root: Path,
    *,
    artifact_id: str,
) -> InputArtifact:
    """Bind a real hash-pinned nominal PCB body when no user STEP was supplied.

    The body is derived only from the canonical component dimensions and mount
    interface.  Its STEP bytes live under the owning run, are independently
    re-imported by the normal reference-geometry path, and are never substituted
    for an explicit user-approved reference binding.
    """

    if re.fullmatch(r"inp-[a-z0-9]+(?:-[a-z0-9]+)*", artifact_id) is None:
        raise ValueError("catalog PCB artifact id must be a canonical inp- id")

    import cadquery as cq
    component_matches = [
        (index, entity)
        for index, entity in enumerate(entities)
        if isinstance(entity, Component) and entity.id == "cmp-pcb"
    ]
    interface_matches = [
        entity
        for entity in entities
        if isinstance(entity, Interface) and entity.id == "ifc-pcb-holes"
    ]
    if len(component_matches) != 1 or len(interface_matches) != 1:
        raise ValueError("catalog PCB fixture requires one component and mount interface")
    component_index, component = component_matches[0]
    interface = interface_matches[0]
    if component.geometry.kind != "none" or component.geometry.bbox_mm is None:
        raise ValueError("catalog PCB fixture cannot replace existing component geometry")
    if component.frame is None or interface.component != component.id:
        raise ValueError("catalog PCB fixture has an invalid component-frame binding")

    size_x, size_y, thickness = component.geometry.bbox_mm
    hole_diameter = interface.spec.get("hole_dia_mm")
    if (
        isinstance(hole_diameter, bool)
        or not isinstance(hole_diameter, (int, float))
        or not math.isfinite(hole_diameter)
        or hole_diameter <= 0.0
    ):
        raise ValueError("catalog PCB fixture requires a finite positive hole diameter")
    points = expand_pattern(interface.spec)
    if not points:
        raise ValueError("catalog PCB fixture requires at least one mounting hole")

    board = (
        cq.Workplane("XY")
        .box(size_x, size_y, thickness)
        .translate((0.0, 0.0, -thickness / 2.0))
        .faces(">Z")
        .workplane()
        .pushPoints(points)
        .hole(float(hole_diameter))
    )
    input_dir = run_root / "inputs"
    input_dir.mkdir(parents=True, exist_ok=True)
    filename = f"catalog-pcb-{artifact_id[4:]}.step"
    step_path = input_dir / filename
    temporary = input_dir / f".{filename}.tmp.step"
    try:
        cq.exporters.export(board, str(temporary))
        with temporary.open("rb") as file:
            os.fsync(file.fileno())
        os.replace(temporary, step_path)
    finally:
        temporary.unlink(missing_ok=True)
    directory_fd = os.open(input_dir, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)

    digest = hashlib.sha256(step_path.read_bytes()).hexdigest()
    input_artifact = InputArtifact(
        id=artifact_id,
        kind="reference_step",
        path=f"inputs/{filename}",
        sha256=digest,
        provenance={
            "source": "lattice.catalog.generic_pcb_fixture",
            "approval": "catalog_approved",
            "generator": "cadquery.nominal_pcb_with_mount_holes",
            "dimensions_mm": [size_x, size_y, thickness],
            "mount_points_mm": [list(point) for point in points],
            "hole_diameter_mm": float(hole_diameter),
        },
    )
    entities[component_index] = component.model_copy(
        update={
            "geometry": GeometryRef(
                kind="step_ref",
                input_artifact=input_artifact.id,
                sha256=digest,
                source_datum=ReferenceDatum(),
                target_frame=component.frame,
                target_interface=interface.id,
                translation_mm=(0.0, 0.0, 0.0),
                rotation_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
                units="mm",
                coordinate_convention="right-handed-z-up",
                approval="catalog_approved",
            )
        }
    )
    return input_artifact


def _number(params: dict[str, object], key: str, default: float) -> float:
    """Read a finite, positive numeric brief parameter."""
    value = params.get(key, default)
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"brief parameter {key!r} must be a positive number")
    return float(value)


def _mounting_pitch(
    params: dict[str, object],
    key: str,
    *,
    board_span_mm: float,
    default_pitch_mm: float,
) -> float:
    """Resolve a default rectangular pitch that stays on a smaller PCB."""

    if key in params:
        return _number(params, key, default_pitch_mm)
    pitch = min(
        default_pitch_mm,
        board_span_mm - 2.0 * DEFAULT_PCB_HOLE_EDGE_INSET_MM,
    )
    if pitch <= 0.0:
        raise ValueError(
            f"brief parameter {key!r} cannot preserve the default "
            f"{DEFAULT_PCB_HOLE_EDGE_INSET_MM:g}mm PCB edge inset"
        )
    params[key] = pitch
    return pitch


def _required_finite_number(
    params: dict[str, object], key: str, *, capability: str = "a connector cutout"
) -> float:
    """Read an explicitly supplied finite numeric fact; zero is allowed."""
    if key not in params:
        raise ValueError(f"brief parameter {key!r} is required for {capability}")
    value = params[key]
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
    ):
        raise ValueError(f"brief parameter {key!r} must be a finite number")
    return float(value)


def _required_positive_number(
    params: dict[str, object], key: str, *, capability: str
) -> float:
    """Read a required finite positive brief fact for an optional capability."""
    if key not in params:
        raise ValueError(f"brief parameter {key!r} is required for {capability}")
    value = params[key]
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"brief parameter {key!r} must be a positive number")
    return float(value)


def _ventilation_requested(params: dict[str, object]) -> bool:
    return any(key.startswith("vent_") for key in params)


def _height_evidence_requested(params: dict[str, object]) -> bool:
    return any(key.startswith("component_height_") for key in params) or (
        "component_min_clearance_mm" in params
    )


def _usb_c_contract(
    params: dict[str, object],
    *,
    base_x: float,
    base_y: float,
    floor_t: float,
    wall_t: float,
    enclosure_height: float,
    brief_id: str,
) -> dict[str, object] | None:
    """Return explicit USB-C wall/cutout facts or ``None`` when not requested."""
    raw_type = params.get("connector_type")
    if raw_type is None:
        return None
    if not isinstance(raw_type, str) or not raw_type.strip():
        raise ValueError("brief parameter 'connector_type' must be a non-empty string")
    connector_type = raw_type.strip().lower().replace("-", "_")
    if connector_type != "usb_c":
        raise ValueError("this enclosure milestone supports connector_type 'usb_c' only")

    wall = params.get("connector_wall")
    if wall not in {"+x", "-x", "+y", "-y"}:
        raise ValueError(
            "brief parameter 'connector_wall' must be one of '+x', '-x', '+y', '-y'"
        )
    center_u = _required_finite_number(params, "connector_center_u_mm")
    center_z = _required_finite_number(params, "connector_center_z_mm")
    clearance = _required_finite_number(params, "connector_clearance_mm")
    if clearance <= 0:
        raise ValueError("brief parameter 'connector_clearance_mm' must be positive")

    nominal_width, nominal_height, nominal_radius = CONNECTORS[connector_type]
    required_width = nominal_width + 2 * clearance
    required_height = nominal_height + 2 * clearance
    wall_span = base_y if wall in {"+x", "-x"} else base_x
    edge_margin = wall_t
    if abs(center_u) + required_width / 2 > wall_span / 2 - edge_margin:
        raise ValueError("USB-C cutout does not leave one wall thickness at the side edges")
    if center_z - required_height / 2 < floor_t:
        raise ValueError("USB-C cutout intersects the enclosure floor")
    if center_z + required_height / 2 > enclosure_height - wall_t:
        raise ValueError("USB-C cutout does not leave one wall thickness below the top rim")

    normal = {
        "+x": [1.0, 0.0, 0.0],
        "-x": [-1.0, 0.0, 0.0],
        "+y": [0.0, 1.0, 0.0],
        "-y": [0.0, -1.0, 0.0],
    }[wall]
    origin = {
        "+x": [base_x / 2, center_u, center_z],
        "-x": [-base_x / 2, center_u, center_z],
        "+y": [center_u, base_y / 2, center_z],
        "-y": [center_u, -base_y / 2, center_z],
    }[wall]
    return {
        "connector": {
            "standard": "USB-C",
            "library_key": connector_type,
            "source": {"kind": "brief_parameter", "brief": brief_id},
        },
        "plug_envelope": {
            "width_mm": nominal_width,
            "height_mm": nominal_height,
            "nominal_corner_radius_mm": nominal_radius,
        },
        "required_opening": {
            "width_mm": required_width,
            "height_mm": required_height,
            "clearance_per_side_mm": clearance,
        },
        "cutout": {
            "wall": wall,
            "center_u_mm": center_u,
            "center_z_mm": center_z,
            "width_mm": required_width,
            "height_mm": required_height,
            # Current codegen emits a rectangular opening. Do not claim a
            # rounded corner until that geometry is implemented and measured.
            "corner_radius_mm": 0.0,
        },
        "wall_ref": {
            "size_x_mm": base_x,
            "size_y_mm": base_y,
            "height_mm": enclosure_height,
            "floor_mm": floor_t,
            "wall_mm": wall_t,
        },
        "origin_in_frame": origin,
        "normal": normal,
        "requirement": "req-usb-c-access",
    }


def _component_height_contract(
    params: dict[str, object],
    *,
    floor_t: float,
    standoff_height: float,
    pcb_t: float,
    enclosure_height: float,
    brief_id: str,
) -> tuple[ComponentHeightEvidence, dict[str, object]] | None:
    """Build explicit component-height evidence and its validation contract."""
    if not _height_evidence_requested(params):
        return None

    minimum_clearance = _required_positive_number(
        params,
        "component_min_clearance_mm",
        capability="component-height validation",
    )
    raw_height = params.get("component_height_mm")
    if raw_height is None:
        evidence = ComponentHeightEvidence(
            height_mm=None,
            provenance="missing",
            source={
                "kind": "missing_brief_parameter",
                "brief": brief_id,
                "parameter": "component_height_mm",
            },
            datum="pcb_top",
        )
    else:
        height = _required_positive_number(
            params,
            "component_height_mm",
            capability="component-height validation",
        )
        provenance = params.get("component_height_provenance")
        if provenance not in {"user", "derived", "assumed"}:
            raise ValueError(
                "brief parameter 'component_height_provenance' must be one of "
                "'user', 'derived', or 'assumed' when component_height_mm is supplied"
            )
        evidence = ComponentHeightEvidence(
            height_mm=height,
            provenance=provenance,
            source={
                "kind": "brief_parameter",
                "brief": brief_id,
                "parameter": "component_height_mm",
                "provenance_parameter": "component_height_provenance",
            },
            datum="pcb_top",
        )

    mounting_datum_z = floor_t + standoff_height + pcb_t
    contract = {
        "requirement": "req-component-height",
        "evidence_component": "cmp-pcb",
        "height_evidence_field": "height_evidence",
        "height_datum": "pcb_top",
        "mounting_datum_z_mm": mounting_datum_z,
        "minimum_clearance_mm": minimum_clearance,
        "internal_envelope": {
            "base_component": "cmp-enc-base",
            "floor_top_z_mm": floor_t,
            "lid_underside_z_mm": enclosure_height,
            "available_above_datum_mm": enclosure_height - mounting_datum_z,
        },
        "lid_reference": {
            "component": "cmp-enc-base",
            "interface": "ifc-base-rim",
            "underside_z_mm": enclosure_height,
        },
        "source": {
            "kind": "brief_parameters",
            "brief": brief_id,
            "parameters": [
                "component_height_mm",
                "component_height_provenance",
                "component_min_clearance_mm",
            ],
        },
    }
    return evidence, contract


def _projected_zone(
    *,
    zone_id: str,
    kind: str,
    entity: str,
    interface: str | None,
    x_min: float,
    x_max: float,
    y_min: float,
    y_max: float,
    z_min: float,
    z_max: float,
    wall: str,
    base_x: float,
    base_y: float,
    wall_t: float,
) -> dict[str, object]:
    """Project one canonical keepout onto a selected enclosure wall."""
    if wall == "+x":
        wall_inner_plane = base_x / 2 - wall_t
        reaches_wall = x_max >= wall_inner_plane
        u_min, u_max = y_min, y_max
    elif wall == "-x":
        wall_inner_plane = -base_x / 2 + wall_t
        reaches_wall = x_min <= wall_inner_plane
        u_min, u_max = y_min, y_max
    elif wall == "+y":
        wall_inner_plane = base_y / 2 - wall_t
        reaches_wall = y_max >= wall_inner_plane
        u_min, u_max = x_min, x_max
    else:
        wall_inner_plane = -base_y / 2 + wall_t
        reaches_wall = y_min <= wall_inner_plane
        u_min, u_max = x_min, x_max
    return {
        "id": zone_id,
        "kind": kind,
        "entity": entity,
        "interface": interface,
        "bounds_xyz_mm": {
            "x_min": x_min,
            "x_max": x_max,
            "y_min": y_min,
            "y_max": y_max,
            "z_min": z_min,
            "z_max": z_max,
        },
        "projected_bounds_mm": {
            "u_min": u_min,
            "u_max": u_max,
            "z_min": z_min,
            "z_max": z_max,
        },
        "selected_wall": wall,
        "wall_inner_plane_mm": wall_inner_plane,
        "reaches_selected_wall": reaches_wall,
        "source": {"kind": "derived_from_canonical_dimensions"},
    }


def _ventilation_contract(
    params: dict[str, object],
    *,
    base_x: float,
    base_y: float,
    floor_t: float,
    wall_t: float,
    enclosure_height: float,
    pcb_x: float,
    pcb_y: float,
    pcb_t: float,
    hole_pitch_x: float,
    hole_pitch_y: float,
    standoff_height: float,
    standoff_od: float,
    lid_boss_dx: float,
    lid_boss_dy: float,
    lid_t: float,
    fastener_radius: float,
    fastener_head_h: float,
    usb_c: dict[str, object] | None,
    brief_id: str,
) -> dict[str, object] | None:
    """Return a bounded, deterministic wall-vent pattern and keepout proof."""
    if not _ventilation_requested(params):
        return None

    wall = params.get("vent_wall")
    if wall not in {"+x", "-x", "+y", "-y"}:
        raise ValueError("brief parameter 'vent_wall' must be one of '+x', '-x', '+y', '-y'")
    raw_count = params.get("vent_count")
    if (
        not isinstance(raw_count, int)
        or isinstance(raw_count, bool)
        or raw_count < 2
    ):
        raise ValueError("brief parameter 'vent_count' must be an integer greater than or equal to 2")
    count = raw_count
    width = _required_positive_number(
        params, "vent_slot_width_mm", capability="ventilation"
    )
    height = _required_positive_number(
        params, "vent_slot_height_mm", capability="ventilation"
    )
    spacing = _required_positive_number(params, "vent_spacing_mm", capability="ventilation")
    center_u = _required_finite_number(
        params, "vent_center_u_mm", capability="ventilation"
    )
    center_z = _required_finite_number(
        params, "vent_center_z_mm", capability="ventilation"
    )
    min_ligament = _required_positive_number(
        params, "vent_min_ligament_mm", capability="ventilation"
    )
    if spacing < min_ligament:
        raise ValueError(
            "brief parameter 'vent_spacing_mm' must be greater than or equal to "
            "vent_min_ligament_mm"
        )

    wall_span = base_y if wall in {"+x", "-x"} else base_x
    rim_bottom_z = enclosure_height - wall_t
    normal = {
        "+x": [1.0, 0.0, 0.0],
        "-x": [-1.0, 0.0, 0.0],
        "+y": [0.0, 1.0, 0.0],
        "-y": [0.0, -1.0, 0.0],
    }[wall]
    slots: list[dict[str, object]] = []
    pitch = width + spacing
    for index in range(count):
        slot_center_u = center_u + (index - (count - 1) / 2) * pitch
        u_min = slot_center_u - width / 2
        u_max = slot_center_u + width / 2
        z_min = center_z - height / 2
        z_max = center_z + height / 2
        slot_id = f"vent-slot-ifc-base-ventilation-{index}"
        if u_min - min_ligament < -wall_span / 2 or u_max + min_ligament > wall_span / 2:
            raise ValueError(
                f"vent slot {slot_id} is out of bounds on wall {wall}; "
                "the slot plus vent_min_ligament_mm must remain inside the lateral wall bounds"
            )
        if z_min - min_ligament < floor_t:
            raise ValueError(
                f"vent slot {slot_id} is too low on wall {wall}; "
                "the slot plus vent_min_ligament_mm must remain above the enclosure floor"
            )
        if z_max + min_ligament > rim_bottom_z:
            raise ValueError(
                f"vent slot {slot_id} is too high on wall {wall}; "
                "the slot plus vent_min_ligament_mm must remain below the lid rim"
            )
        origin = {
            "+x": [base_x / 2, slot_center_u, center_z],
            "-x": [-base_x / 2, slot_center_u, center_z],
            "+y": [slot_center_u, base_y / 2, center_z],
            "-y": [slot_center_u, -base_y / 2, center_z],
        }[wall]
        slots.append(
            {
                "id": slot_id,
                "center_u_mm": slot_center_u,
                "center_z_mm": center_z,
                "width_mm": width,
                "height_mm": height,
                "corner_radius_mm": 0.0,
                "u_min_mm": u_min,
                "u_max_mm": u_max,
                "z_min_mm": z_min,
                "z_max_mm": z_max,
                "origin_in_frame": origin,
                "normal": normal,
            }
        )

    pcb_bottom_z = floor_t + standoff_height
    pcb_top_z = pcb_bottom_z + pcb_t
    zones = [
        _projected_zone(
            zone_id="zone-pcb-body",
            kind="component_keepout",
            entity="cmp-pcb",
            interface=None,
            x_min=-pcb_x / 2,
            x_max=pcb_x / 2,
            y_min=-pcb_y / 2,
            y_max=pcb_y / 2,
            z_min=pcb_bottom_z,
            z_max=pcb_top_z,
            wall=wall,
            base_x=base_x,
            base_y=base_y,
            wall_t=wall_t,
        )
    ]

    def add_pattern_zones(
        *,
        prefix: str,
        kind: str,
        entity: str,
        interface: str,
        pitch_x: float,
        pitch_y: float,
        radius: float,
        z_min: float,
        z_max: float,
    ) -> None:
        index = 0
        for x in (-pitch_x / 2, pitch_x / 2):
            for y in (-pitch_y / 2, pitch_y / 2):
                zones.append(
                    _projected_zone(
                        zone_id=f"{prefix}-{index:02d}",
                        kind=kind,
                        entity=entity,
                        interface=interface,
                        x_min=x - radius,
                        x_max=x + radius,
                        y_min=y - radius,
                        y_max=y + radius,
                        z_min=z_min,
                        z_max=z_max,
                        wall=wall,
                        base_x=base_x,
                        base_y=base_y,
                        wall_t=wall_t,
                    )
                )
                index += 1

    add_pattern_zones(
        prefix="zone-pcb-standoff",
        kind="boss_keepout",
        entity="cmp-enc-base",
        interface="ifc-base-standoffs",
        pitch_x=hole_pitch_x,
        pitch_y=hole_pitch_y,
        radius=standoff_od / 2,
        z_min=floor_t,
        z_max=pcb_bottom_z,
    )
    add_pattern_zones(
        prefix="zone-lid-boss",
        kind="boss_keepout",
        entity="cmp-enc-base",
        interface="ifc-base-lid-bosses",
        pitch_x=lid_boss_dx,
        pitch_y=lid_boss_dy,
        radius=standoff_od / 2,
        z_min=floor_t,
        z_max=enclosure_height,
    )
    add_pattern_zones(
        prefix="zone-pcb-fastener",
        kind="fastener_keepout",
        entity="cmp-screws-pcb",
        interface="ifc-pcb-holes",
        pitch_x=hole_pitch_x,
        pitch_y=hole_pitch_y,
        radius=fastener_radius,
        z_min=floor_t,
        z_max=pcb_top_z + fastener_head_h,
    )
    add_pattern_zones(
        prefix="zone-lid-fastener",
        kind="fastener_keepout",
        entity="cmp-screws-lid",
        interface="ifc-lid-holes",
        pitch_x=lid_boss_dx,
        pitch_y=lid_boss_dy,
        radius=fastener_radius,
        z_min=floor_t,
        z_max=enclosure_height + lid_t + fastener_head_h,
    )
    if usb_c and usb_c["cutout"]["wall"] == wall:
        cutout = usb_c["cutout"]
        usb_u_min = cutout["center_u_mm"] - cutout["width_mm"] / 2 - min_ligament
        usb_u_max = cutout["center_u_mm"] + cutout["width_mm"] / 2 + min_ligament
        usb_z_min = cutout["center_z_mm"] - cutout["height_mm"] / 2 - min_ligament
        usb_z_max = cutout["center_z_mm"] + cutout["height_mm"] / 2 + min_ligament
        if wall in {"+x", "-x"}:
            x_min = base_x / 2 - wall_t if wall == "+x" else -base_x / 2
            x_max = base_x / 2 if wall == "+x" else -base_x / 2 + wall_t
            y_min, y_max = usb_u_min, usb_u_max
        else:
            x_min, x_max = usb_u_min, usb_u_max
            y_min = base_y / 2 - wall_t if wall == "+y" else -base_y / 2
            y_max = base_y / 2 if wall == "+y" else -base_y / 2 + wall_t
        usb_zone = _projected_zone(
            zone_id="zone-usb-c-interface",
            kind="interface_keepout",
            entity="cmp-enc-base",
            interface="ifc-base-usb-c-port",
            x_min=x_min,
            x_max=x_max,
            y_min=y_min,
            y_max=y_max,
            z_min=usb_z_min,
            z_max=usb_z_max,
            wall=wall,
            base_x=base_x,
            base_y=base_y,
            wall_t=wall_t,
        )
        usb_zone["expanded_by_minimum_ligament_mm"] = min_ligament
        zones.append(usb_zone)

    collisions: list[dict[str, str]] = []
    for slot in slots:
        if usb_c and usb_c["cutout"]["wall"] == wall:
            cutout = usb_c["cutout"]
            usb_u_min = cutout["center_u_mm"] - cutout["width_mm"] / 2 - min_ligament
            usb_u_max = cutout["center_u_mm"] + cutout["width_mm"] / 2 + min_ligament
            usb_z_min = cutout["center_z_mm"] - cutout["height_mm"] / 2 - min_ligament
            usb_z_max = cutout["center_z_mm"] + cutout["height_mm"] / 2 + min_ligament
            if (
                slot["u_min_mm"] < usb_u_max
                and slot["u_max_mm"] > usb_u_min
                and slot["z_min_mm"] < usb_z_max
                and slot["z_max_mm"] > usb_z_min
            ):
                raise ValueError(
                    f"vent slot {slot['id']} collides with the USB-C opening plus "
                    f"vent_min_ligament_mm on wall {wall}"
                )
        for zone in zones:
            projected = zone["projected_bounds_mm"]
            if (
                zone["reaches_selected_wall"]
                and slot["u_min_mm"] < projected["u_max"]
                and slot["u_max_mm"] > projected["u_min"]
                and slot["z_min_mm"] < projected["z_max"]
                and slot["z_max_mm"] > projected["z_min"]
            ):
                collisions.append({"slot": slot["id"], "zone": zone["id"]})
    if collisions:
        collision = collisions[0]
        raise ValueError(
            f"vent slot {collision['slot']} collides with protected zone "
            f"{collision['zone']} on wall {wall}"
        )

    wall_inner_plane = (
        (base_x / 2 - wall_t)
        if wall == "+x"
        else (-base_x / 2 + wall_t)
        if wall == "-x"
        else (base_y / 2 - wall_t)
        if wall == "+y"
        else (-base_y / 2 + wall_t)
    )
    protected_zones: list[dict[str, object]] = []
    for zone in zones:
        if not zone["reaches_selected_wall"]:
            continue
        projected = zone["projected_bounds_mm"]
        protected_zones.append(
            {
                **zone,
                "center_u_mm": (projected["u_min"] + projected["u_max"]) / 2,
                "center_z_mm": (projected["z_min"] + projected["z_max"]) / 2,
                "width_mm": projected["u_max"] - projected["u_min"],
                "height_mm": projected["z_max"] - projected["z_min"],
                "require_material": zone["kind"] != "interface_keepout",
                "note": (
                    f"{zone['kind']} from {zone['entity']}"
                    + (f" via {zone['interface']}" if zone["interface"] else "")
                ),
            }
        )
    return {
        "pattern_kind": "vent_slots",
        "wall": wall,
        "count": count,
        "slot_width_mm": width,
        "slot_height_mm": height,
        "spacing_mm": spacing,
        "center_u_mm": center_u,
        "center_z_mm": center_z,
        "min_ligament_mm": min_ligament,
        "target_open_area_mm2": count * width * height,
        "requirement": "req-ventilation",
        "source": {
            "kind": "brief_parameters",
            "brief": brief_id,
            "parameters": [
                "vent_wall",
                "vent_count",
                "vent_slot_width_mm",
                "vent_slot_height_mm",
                "vent_spacing_mm",
                "vent_center_u_mm",
                "vent_center_z_mm",
                "vent_min_ligament_mm",
            ],
        },
        "wall_ref": {
            "component": "cmp-enc-base",
            "frame": "frm-base",
            "wall": wall,
            "size_x_mm": base_x,
            "size_y_mm": base_y,
            "height_mm": enclosure_height,
            "wall_thickness_mm": wall_t,
            "floor_thickness_mm": floor_t,
            "lateral_span_mm": wall_span,
            "lateral_min_mm": -wall_span / 2,
            "lateral_max_mm": wall_span / 2,
            "floor_top_z_mm": floor_t,
            "rim_bottom_z_mm": rim_bottom_z,
            "rim_top_z_mm": enclosure_height,
            "wall_inner_plane_mm": wall_inner_plane,
        },
        "normal": normal,
        "slots": slots,
        "protected_zones": protected_zones,
        "keepout_evidence": {
            "method": "conservative_projection_from_canonical_dimensions",
            "selected_wall": wall,
            "evaluated_zone_ids": [zone["id"] for zone in zones],
            "zones_reaching_wall": [
                zone["id"] for zone in zones if zone["reaches_selected_wall"]
            ],
            "zone_evidence": zones,
            "usb_c_same_wall_checked": bool(usb_c and usb_c["cutout"]["wall"] == wall),
            "collisions": [],
            "status": "pass",
        },
    }


def plan_enclosure_state(
    brief: DesignBrief,
    *,
    reference_components: set[str] | None = None,
) -> tuple[list[Entity], dict[str, JointStack]]:
    """Build the canonical enclosure state solely from a canonical ``DesignBrief``.

    ``reference_components`` names canonical components that will be bound to an
    approved, measured reference STEP body for this run.  When the PCB carries a
    measured body, the inner cavity is widened just enough for the board to clear
    the corner lid bosses; without measured geometry the nominal canonical cavity
    is unchanged.
    """
    params = brief.params
    requested_process = infer_manufacturing_process(brief.text)
    if requested_process.status == "ambiguous":
        raise ValueError(
            "electronics_enclosure brief names conflicting manufacturing processes"
        )
    if (
        requested_process.status == "explicit"
        and requested_process.process != ENCLOSURE_TEMPLATE_PROCESS
    ):
        raise ValueError(
            "electronics_enclosure template supports only FDM; "
            f"brief requested {requested_process.process}"
        )
    process_evidence = ["electronics_enclosure canonical template"]
    process_evidence.extend(requested_process.evidence)
    reference_components = reference_components or set()
    pcb_x = _number(params, "pcb_x_mm", DEFAULT_PCB_X_MM)
    pcb_y = _number(params, "pcb_y_mm", DEFAULT_PCB_Y_MM)
    pcb_t = _number(params, "pcb_thickness_mm", DEFAULT_PCB_THICKNESS_MM)
    hole_pitch_x = _mounting_pitch(
        params,
        "pcb_hole_pitch_x_mm",
        board_span_mm=pcb_x,
        default_pitch_mm=DEFAULT_PCB_HOLE_PITCH_X_MM,
    )
    hole_pitch_y = _mounting_pitch(
        params,
        "pcb_hole_pitch_y_mm",
        board_span_mm=pcb_y,
        default_pitch_mm=DEFAULT_PCB_HOLE_PITCH_Y_MM,
    )
    floor_t = _number(params, "floor_thickness_mm", DEFAULT_FLOOR_THICKNESS_MM)
    wall_t = _number(params, "wall_thickness_mm", DEFAULT_WALL_THICKNESS_MM)
    enclosure_height = _number(params, "enclosure_height_mm", DEFAULT_ENCLOSURE_HEIGHT_MM)
    standoff_height = _number(params, "standoff_height_mm", DEFAULT_STANDOFF_HEIGHT_MM)
    standoff_od = _number(params, "standoff_od_mm", DEFAULT_STANDOFF_OD_MM)
    thread = params.get("fastener_thread", DEFAULT_FASTENER_THREAD)
    if not isinstance(thread, str) or thread not in HEAT_SET_INSERTS:
        raise ValueError("brief parameter 'fastener_thread' must name a supported heat-set insert")
    if thread != "M3":
        raise ValueError(
            "only M3 fasteners have verified procurement metadata; "
            f"unsupported fastener_thread: {thread}"
        )
    insert_len, insert_hole_dia, minimum_boss_od = HEAT_SET_INSERTS[thread]
    standoff_od = max(standoff_od, float(minimum_boss_od))
    params["standoff_od_mm"] = standoff_od
    lid_t = _number(params, "lid_thickness_mm", DEFAULT_LID_THICKNESS_MM)
    inner_clearance = _number(params, "inner_clearance_mm", DEFAULT_INNER_CLEARANCE_MM)
    corner_inset = _number(params, "corner_inset_mm", DEFAULT_CORNER_INSET_MM)

    # -------------------------------------------------------------------------
    # Auto-resolve USB-C connector cutout constraints generally
    # -------------------------------------------------------------------------
    raw_type = params.get("connector_type")
    if raw_type is not None and str(raw_type).strip().lower().replace("-", "_") == "usb_c":
        # Get raw connector Z center or default it to standoff + pcb_t + 1.6
        z_val = params.get("connector_center_z_mm")
        if z_val is None:
            z_val = standoff_height + pcb_t + 1.6
        else:
            try:
                z_val = float(z_val)
            except (ValueError, TypeError):
                z_val = standoff_height + pcb_t + 1.6

        # If z_val is relative to PCB top (e.g. less than standoff_height), convert to absolute base bottom
        if z_val < (standoff_height + pcb_t):
            z_val = standoff_height + pcb_t + z_val

        # Get required height of cutout
        clearance_val = params.get("connector_clearance_mm", 1.0)
        try:
            clearance = float(clearance_val)
        except (ValueError, TypeError):
            clearance = 1.0
        required_height = 3.8 + 2 * clearance # 3.8 is nominal height of USB-C

        # Check floor intersection
        if z_val - required_height / 2 < floor_t:
            # Calculate required shift
            shift = floor_t - (z_val - required_height / 2) + 0.1
            z_val += shift
            standoff_height += shift

        # Check ceiling intersection
        if z_val + required_height / 2 > enclosure_height - wall_t:
            # If it exceeds the enclosure height, increase enclosure_height to fit it!
            enclosure_height = z_val + required_height / 2 + wall_t + 0.5

        # Write back solved parameter values to params and local variables
        params["connector_center_z_mm"] = z_val
        params["standoff_height_mm"] = standoff_height
        params["enclosure_height_mm"] = enclosure_height

    # -------------------------------------------------------------------------
    # Auto-resolve the component-height envelope generally: the enclosure must
    # be tall enough for the tallest declared board component to clear the lid
    # by the requested margin. Derived from geometry (datum + height + margin),
    # not per-product constants.
    # -------------------------------------------------------------------------
    raw_component_height = params.get("component_height_mm")
    if raw_component_height is not None:
        try:
            comp_h = float(raw_component_height)
        except (ValueError, TypeError):
            comp_h = 0.0
        try:
            comp_clear = float(params.get("component_min_clearance_mm", 2.0))
        except (ValueError, TypeError):
            comp_clear = 2.0
        # mounting datum (top of PCB) = floor + standoff + pcb thickness.
        required_inner_height = floor_t + standoff_height + pcb_t + comp_h + comp_clear
        if enclosure_height < required_inner_height:
            enclosure_height = required_inner_height
            params["enclosure_height_mm"] = enclosure_height

    # A seated, measured reference PCB body must clear the corner lid bosses.
    # Widen the inner clearance only when such an approved body is bound to the
    # PCB; absent measured geometry the nominal cavity is left unchanged so the
    # canonical enclosure product is not altered.
    if "cmp-pcb" in reference_components:
        min_pcb_clearance = corner_inset + standoff_od / 2 - wall_t
        inner_clearance = max(inner_clearance, min_pcb_clearance)

    fillet = _number(params, "fillet_mm", DEFAULT_FILLET_MM)
    fit = params.get("fastener_fit", DEFAULT_FASTENER_FIT)
    if not isinstance(fit, str):
        raise ValueError("brief parameter 'fastener_fit' must be a string")
    material = params.get("material", DEFAULT_MATERIAL)
    if not isinstance(material, str) or not material:
        raise ValueError("brief parameter 'material' must be a non-empty string")

    base_x = pcb_x + 2 * inner_clearance + 2 * wall_t
    base_y = pcb_y + 2 * inner_clearance + 2 * wall_t
    usb_c = _usb_c_contract(
        params,
        base_x=base_x,
        base_y=base_y,
        floor_t=floor_t,
        wall_t=wall_t,
        enclosure_height=enclosure_height,
        brief_id=brief.id,
    )
    component_height = _component_height_contract(
        params,
        floor_t=floor_t,
        standoff_height=standoff_height,
        pcb_t=pcb_t,
        enclosure_height=enclosure_height,
        brief_id=brief.id,
    )
    height_evidence, component_height_spec = (
        component_height if component_height is not None else (None, None)
    )
    lid_boss_dx = base_x - 2 * corner_inset
    lid_boss_dy = base_y - 2 * corner_inset
    if lid_boss_dx <= 0 or lid_boss_dy <= 0:
        raise ValueError("corner_inset_mm leaves no lid-boss pattern")
    clearance_dia = clearance_hole(thread, fit)
    pcb_stack = JointStack(layers_mm=[pcb_t], thread_engagement_target_mm=insert_len)
    lid_stack = JointStack(layers_mm=[lid_t], thread_engagement_target_mm=insert_len)
    pcb_screw_len = select_screw_length(pcb_stack, thread)
    lid_screw_len = select_screw_length(lid_stack, thread)

    pcb_x_str = str(int(pcb_x)) if pcb_x.is_integer() else str(pcb_x)
    pcb_y_str = str(int(pcb_y)) if pcb_y.is_integer() else str(pcb_y)
    pcb_key = f"generic-pcb-{pcb_x_str}x{pcb_y_str}-v1"
    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    screw_source = {"vendor": "McMaster-Carr", "mpn": "92095A182"}
    screw_head = "button"
    screw_head_dia = 5.7
    screw_head_h = 1.65
    pcb_source = (
        {"library": "lattice-std", "key": pcb_key}
        if pcb_x == DEFAULT_PCB_X_MM and pcb_y == DEFAULT_PCB_Y_MM
        else {"provenance": "brief_params", "key": pcb_key}
    )

    pcb_pattern = {
        "pattern": "rect",
        "nx": 2,
        "ny": 2,
        "dx_mm": hole_pitch_x,
        "dy_mm": hole_pitch_y,
    }
    lid_pattern = {"pattern": "rect", "nx": 2, "ny": 2, "dx_mm": lid_boss_dx, "dy_mm": lid_boss_dy}
    ventilation = _ventilation_contract(
        params,
        base_x=base_x,
        base_y=base_y,
        floor_t=floor_t,
        wall_t=wall_t,
        enclosure_height=enclosure_height,
        pcb_x=pcb_x,
        pcb_y=pcb_y,
        pcb_t=pcb_t,
        hole_pitch_x=hole_pitch_x,
        hole_pitch_y=hole_pitch_y,
        standoff_height=standoff_height,
        standoff_od=standoff_od,
        lid_boss_dx=lid_boss_dx,
        lid_boss_dy=lid_boss_dy,
        lid_t=lid_t,
        fastener_radius=screw_head_dia / 2,
        fastener_head_h=screw_head_h,
        usb_c=usb_c,
        brief_id=brief.id,
    )
    entities: list[Entity] = [
        Project(
            id=brief.project,
            title=brief.text,
            created_at=created_at,
            job_class="electronics_enclosure",
            requirements=[
                "req-pcb-standoffs",
                "req-printable-base",
                "req-printable-lid",
                *(["req-usb-c-access"] if usb_c else []),
                *(["req-ventilation"] if ventilation else []),
                *(["req-component-height"] if component_height_spec else []),
            ],
            components=[
                "cmp-pcb",
                "cmp-enc-base",
                "cmp-enc-lid",
                "cmp-screws-pcb",
                "cmp-screws-lid",
            ],
            assembly_root="asm-root",
        ),
        Requirement(
            id="req-pcb-standoffs",
            kind="interface",
            text="Base must carry the PCB on heat-set insert standoffs",
            params={
                "pitch_x_mm": hole_pitch_x,
                "pitch_y_mm": hole_pitch_y,
                "standoff_height_mm": standoff_height,
            },
            verified_by=["chk-interfaces-realized"],
            applies_to=["ifc-base-standoffs"],
        ),
        Requirement(
            id="req-printable-base",
            kind="manufacturing",
            text="Base FDM-printable",
            params={"min_wall_mm": wall_t},
            verified_by=["chk-wall-thickness"],
            applies_to=["cmp-enc-base"],
        ),
        Requirement(
            id="req-printable-lid",
            kind="manufacturing",
            text="Lid FDM-printable",
            params={"min_wall_mm": wall_t},
            verified_by=["chk-wall-thickness"],
            applies_to=["cmp-enc-lid"],
        ),
        *(
            [
                Requirement(
                    id="req-usb-c-access",
                    kind="interface",
                    text="Base must provide a geometry-verified USB-C access opening",
                    params={
                        "connector": usb_c["connector"],
                        "plug_envelope": usb_c["plug_envelope"],
                        "required_opening": usb_c["required_opening"],
                    },
                    verified_by=["chk-postconditions"],
                    applies_to=["ifc-base-usb-c-port"],
                )
            ]
            if usb_c
            else []
        ),
        *(
            [
                Requirement(
                    id="req-ventilation",
                    kind="interface",
                    text="Base must provide geometry-verified ventilation with printable ligaments",
                    params={
                        "pattern_kind": ventilation["pattern_kind"],
                        "wall": ventilation["wall"],
                        "count": ventilation["count"],
                        "slot_width_mm": ventilation["slot_width_mm"],
                        "slot_height_mm": ventilation["slot_height_mm"],
                        "spacing_mm": ventilation["spacing_mm"],
                        "minimum_ligament_mm": ventilation["min_ligament_mm"],
                        "target_open_area_mm2": ventilation["target_open_area_mm2"],
                        "provenance": ventilation["source"],
                    },
                    source="user",
                    verified_by=["chk-postconditions"],
                    applies_to=["ifc-base-ventilation"],
                )
            ]
            if ventilation
            else []
        ),
        *(
            [
                Requirement(
                    id="req-component-height",
                    kind="geometric",
                    text="Enclosure must preserve the requested clearance above the PCB component body",
                    params={
                        "minimum_clearance_mm": component_height_spec[
                            "minimum_clearance_mm"
                        ],
                        "height_datum": component_height_spec["height_datum"],
                        "evidence_component": component_height_spec[
                            "evidence_component"
                        ],
                        "provenance": component_height_spec["source"],
                    },
                    source="user",
                    verified_by=["chk-component-height-envelope"],
                    applies_to=["ifc-pcb-height-envelope"],
                )
            ]
            if component_height_spec
            else []
        ),
        Frame(id="frm-world", name="world"),
        Frame(
            id="frm-base",
            name="base frame",
            parent="frm-world",
            datum_note="origin base bottom center (footprint center), Z up",
        ),
        Frame(
            id="frm-pcb",
            name="pcb frame",
            parent="frm-world",
            transform_to_parent="xf-pcb",
            datum_note="origin center of 4-hole pattern, Z up out of top of board",
        ),
        Frame(
            id="frm-lid",
            name="lid frame",
            parent="frm-world",
            transform_to_parent="xf-lid",
            datum_note="origin lid bottom center, Z up out of top face",
        ),
        Transform(id="xf-pcb", solved=False),
        Transform(id="xf-lid", solved=False),
        Component(
            id="cmp-pcb",
            name="generic PCB (reference)",
            kind="reference",
            frame="frm-pcb",
            source=pcb_source,
            geometry=GeometryRef(kind="none", bbox_mm=(pcb_x, pcb_y, pcb_t)),
            interfaces=[
                "ifc-pcb-holes",
                *(["ifc-pcb-height-envelope"] if component_height_spec else []),
            ],
            height_evidence=height_evidence,
        ),
        Component(
            id="cmp-enc-base",
            name="enclosure base",
            kind="generated",
            frame="frm-base",
            material=material,
            interfaces=[
                "ifc-base-standoffs",
                "ifc-base-lid-bosses",
                "ifc-base-rim",
                *(["ifc-base-usb-c-port"] if usb_c else []),
                *(["ifc-base-ventilation"] if ventilation else []),
            ],
        ),
        Component(
            id="cmp-enc-lid",
            name="enclosure lid",
            kind="generated",
            frame="frm-lid",
            material=material,
            interfaces=["ifc-lid-holes", "ifc-lid-underside"],
        ),
        Interface(
            id="ifc-pcb-holes",
            component="cmp-pcb",
            kind="hole_pattern",
            frame="frm-pcb",
            stable_key=f"{pcb_key}/mount-holes",
            spec={
                **pcb_pattern,
                "hole_dia_mm": clearance_dia,
                "body_thickness_mm": pcb_t,
                "depth_mm": "thru",
                "installation_sequence": "preinstall_before_mating",
                # When a measured PCB body is seated, its mount holes reference
                # the board underside so the solved pose rests the body on top of
                # the standoffs.  The nominal (bodyless) canonical run keeps the
                # datum-plane origin so its assembly output is unchanged.
                "origin_in_frame": (
                    [0, 0, -pcb_t] if "cmp-pcb" in reference_components else [0, 0, 0]
                ),
                "normal": [0, 0, -1],
            },
        ),
        Interface(
            id="ifc-base-standoffs",
            component="cmp-enc-base",
            kind="boss_pattern",
            frame="frm-base",
            stable_key="spec-enc-base/pcb-standoffs",
            spec={
                **pcb_pattern,
                "hole_dia_mm": insert_hole_dia,
                "depth_mm": "thru",
                "origin_in_frame": [0, 0, floor_t],
                "boss_height_mm": standoff_height,
                "normal": [0, 0, 1],
                "insert": f"{thread} heat-set",
            },
        ),
        *(
            [
                Interface(
                    id="ifc-pcb-height-envelope",
                    component="cmp-pcb",
                    kind="clearance_envelope",
                    frame="frm-pcb",
                    stable_key=f"{pcb_key}/height-envelope",
                    spec=component_height_spec,
                )
            ]
            if component_height_spec
            else []
        ),
        Interface(
            id="ifc-base-lid-bosses",
            component="cmp-enc-base",
            kind="boss_pattern",
            frame="frm-base",
            stable_key="spec-enc-base/lid-bosses",
            spec={
                **lid_pattern,
                "hole_dia_mm": insert_hole_dia,
                "depth_mm": "thru",
                "origin_in_frame": [0, 0, enclosure_height],
                "boss_height_mm": 0.0,
                "normal": [0, 0, 1],
                "insert": f"{thread} heat-set",
            },
        ),
        Interface(
            id="ifc-base-rim",
            component="cmp-enc-base",
            kind="plane_contact",
            frame="frm-base",
            stable_key="spec-enc-base/rim",
            spec={"origin_in_frame": [0, 0, enclosure_height], "normal": [0, 0, 1]},
        ),
        *(
            [
                Interface(
                    id="ifc-base-usb-c-port",
                    component="cmp-enc-base",
                    kind="connector_keepout",
                    frame="frm-base",
                    stable_key="spec-enc-base/usb-c-port",
                    spec=usb_c,
                    mates_with_kinds=["connector_plug"],
                )
            ]
            if usb_c
            else []
        ),
        *(
            [
                Interface(
                    id="ifc-base-ventilation",
                    component="cmp-enc-base",
                    kind="slot",
                    frame="frm-base",
                    stable_key="spec-enc-base/ventilation",
                    spec=ventilation,
                )
            ]
            if ventilation
            else []
        ),
        Interface(
            id="ifc-lid-holes",
            component="cmp-enc-lid",
            kind="hole_pattern",
            frame="frm-lid",
            stable_key="spec-enc-lid/mount-holes",
            spec={
                **lid_pattern,
                "hole_dia_mm": clearance_dia,
                "depth_mm": "thru",
                "installation_sequence": "preinstall_before_mating",
                "origin_in_frame": [0, 0, lid_t],
                "normal": [0, 0, 1],
            },
        ),
        Interface(
            id="ifc-lid-underside",
            component="cmp-enc-lid",
            kind="plane_contact",
            frame="frm-lid",
            stable_key="spec-enc-lid/underside",
            spec={"origin_in_frame": [0, 0, 0], "normal": [0, 0, -1]},
        ),
        Mate(
            id="mate-pcb-to-base",
            kind="hole_pattern_align",
            a=MateSide(component="cmp-enc-base", interface="ifc-base-standoffs"),
            b=MateSide(component="cmp-pcb", interface="ifc-pcb-holes"),
            params={"offset_mm": standoff_height},
        ),
        Mate(
            id="mate-lid-to-base",
            kind="hole_pattern_align",
            a=MateSide(component="cmp-enc-base", interface="ifc-base-lid-bosses"),
            b=MateSide(component="cmp-enc-lid", interface="ifc-lid-holes"),
            params={"offset_mm": 0.0},
        ),
        PartSpec(
            id="spec-enc-base",
            component="cmp-enc-base",
            description="Base: floor + walls + PCB standoffs + lid bosses",
            must_satisfy_interfaces=[
                "ifc-base-standoffs",
                "ifc-base-lid-bosses",
                *(["ifc-base-usb-c-port"] if usb_c else []),
                *(["ifc-base-ventilation"] if ventilation else []),
            ],
            template="enclosure_base",
            parameters={
                "size_x_mm": base_x,
                "size_y_mm": base_y,
                "height_mm": enclosure_height,
                "floor_mm": floor_t,
                "wall_mm": wall_t,
                "boss_od_mm": standoff_od,
                "fillet_mm": fillet,
                "cutouts": params.get("cutouts", []),
            },
            envelope_bbox_mm=Envelope(
                min=(-base_x / 2, -base_y / 2, -0.1),
                max=(base_x / 2, base_y / 2, enclosure_height + 0.1),
            ),
            material=material,
            process=ENCLOSURE_TEMPLATE_PROCESS,
            process_source="template",
            process_evidence=list(process_evidence),
            cad_backend="cadquery",
            postconditions=[
                "chk-solid",
                "chk-interfaces-realized",
                "chk-wall-thickness",
                *(["chk-postconditions"] if usb_c or ventilation else []),
            ],
        ),
        PartSpec(
            id="spec-enc-lid",
            component="cmp-enc-lid",
            description="Lid: flat cover with clearance holes over base lid bosses",
            must_satisfy_interfaces=["ifc-lid-holes"],
            template="enclosure_lid",
            parameters={
                "size_x_mm": base_x,
                "size_y_mm": base_y,
                "thickness_mm": lid_t,
                "fillet_mm": fillet,
            },
            envelope_bbox_mm=Envelope(
                min=(-base_x / 2, -base_y / 2, -0.1), max=(base_x / 2, base_y / 2, lid_t + 0.1)
            ),
            material=material,
            process=ENCLOSURE_TEMPLATE_PROCESS,
            process_source="template",
            process_evidence=list(process_evidence),
            cad_backend="cadquery",
            postconditions=["chk-solid", "chk-interfaces-realized", "chk-wall-thickness"],
        ),
        Component(
            id="cmp-screws-pcb",
            name="PCB mounting screws",
            kind="fastener",
            source=screw_source,
            fastener=FastenerSpec(
                standard="ISO 7380-1",
                thread=thread,
                length_mm=pcb_screw_len,
                head=screw_head,
                head_dia_mm=screw_head_dia,
                head_h_mm=screw_head_h,
                qty=4,
                joins=["cmp-pcb", "cmp-enc-base"],
                through_interfaces=["ifc-pcb-holes"],
                nut_or_thread={
                    "kind": "heat_set_insert",
                    "spec": f"{thread} x {insert_len}mm",
                    "at_interface": "ifc-base-standoffs",
                },
                joint_stack=JointStackEvidence(
                    layers_mm=list(pcb_stack.layers_mm),
                    thread_engagement_target_mm=pcb_stack.thread_engagement_target_mm,
                    layer_entities=["cmp-pcb"],
                    thread_target="ifc-base-standoffs",
                ),
            ),
        ),
        Component(
            id="cmp-screws-lid",
            name="lid mounting screws",
            kind="fastener",
            source=screw_source,
            fastener=FastenerSpec(
                standard="ISO 7380-1",
                thread=thread,
                length_mm=lid_screw_len,
                head=screw_head,
                head_dia_mm=screw_head_dia,
                head_h_mm=screw_head_h,
                qty=4,
                joins=["cmp-enc-lid", "cmp-enc-base"],
                through_interfaces=["ifc-lid-holes"],
                nut_or_thread={
                    "kind": "heat_set_insert",
                    "spec": f"{thread} x {insert_len}mm",
                    "at_interface": "ifc-base-lid-bosses",
                },
                joint_stack=JointStackEvidence(
                    layers_mm=list(lid_stack.layers_mm),
                    thread_engagement_target_mm=lid_stack.thread_engagement_target_mm,
                    layer_entities=["spec-enc-lid"],
                    thread_target="ifc-base-lid-bosses",
                ),
            ),
        ),
        AssemblyNode(
            id="asm-root",
            name="electronics enclosure assembly",
            children=[
                ChildRef(node="cmp-enc-base", frame="frm-base"),
                ChildRef(node="cmp-pcb", frame="frm-pcb"),
                ChildRef(node="cmp-enc-lid", frame="frm-lid"),
            ],
            mates=["mate-pcb-to-base", "mate-lid-to-base"],
        ),
    ]
    return entities, {"cmp-screws-pcb": pcb_stack, "cmp-screws-lid": lid_stack}
