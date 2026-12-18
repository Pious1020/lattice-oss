"""OpenCascade implementations for the stable Contract III helper nodes."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from cad_ir.feature_helpers import (
    BossNode,
    ContractIIINode,
    HexPanelNode,
    InterferenceCheckNode,
    PortCutoutNode,
    StandoffNode,
    TongueGrooveLipNode,
)


class FeatureHelperBackendError(RuntimeError):
    """Typed backend failure translated by the feature kernel."""

    def __init__(self, code: str, message: str, *, path: str) -> None:
        self.code = code
        self.path = path
        super().__init__(" ".join(str(message).split())[:480])


def _workplane(cq: Any, shape: Any) -> Any:
    return shape if hasattr(shape, "val") else cq.Workplane("XY").newObject([shape])


def _bbox(shape: Any) -> dict[str, list[float]]:
    value = shape.val() if hasattr(shape, "val") else shape
    bounds = value.BoundingBox()
    return {
        "min": [float(bounds.xmin), float(bounds.ymin), float(bounds.zmin)],
        "max": [float(bounds.xmax), float(bounds.ymax), float(bounds.zmax)],
    }


def _annular_cylinder(
    cq: Any,
    *,
    center: Sequence[float],
    outer_diameter: float,
    inner_diameter: float,
    height: float,
    pocket_depth: float,
) -> Any:
    origin = cq.Vector(*center)
    axis = cq.Vector(0, 0, 1)
    outer = cq.Solid.makeCylinder(outer_diameter / 2.0, height, origin, axis)
    pocket_start = (
        origin
        if math.isclose(pocket_depth, height, rel_tol=0.0, abs_tol=1.0e-12)
        else cq.Vector(center[0], center[1], center[2] + height - pocket_depth)
    )
    pocket = cq.Solid.makeCylinder(inner_diameter / 2.0, pocket_depth, pocket_start, axis)
    return cq.Workplane("XY").newObject([outer.cut(pocket)])


def _boss(cq: Any, node: BossNode) -> tuple[Any, dict[str, Any]]:
    p = node.parameters
    pocket_depth = p.height_mm if p.pocket_depth_mm == "through" else p.pocket_depth_mm
    shape = _annular_cylinder(
        cq,
        center=p.center_mm,
        outer_diameter=p.outer_diameter_mm,
        inner_diameter=p.pocket_diameter_mm,
        height=p.height_mm,
        pocket_depth=pocket_depth,
    )
    return shape, {
        "geometry": "annular_boss",
        "outer_diameter_mm": p.outer_diameter_mm,
        "pocket_depth_mm": pocket_depth,
        "pocket_diameter_mm": p.pocket_diameter_mm,
        "radial_clearance_mm": p.radial_clearance_mm,
        "volume_mm3": float(shape.val().Volume()),
    }


def _standoff(cq: Any, node: StandoffNode) -> tuple[Any, dict[str, Any]]:
    p = node.parameters
    shape = _annular_cylinder(
        cq,
        center=p.center_mm,
        outer_diameter=p.outer_diameter_mm,
        inner_diameter=p.bore_diameter_mm,
        height=p.height_mm,
        pocket_depth=p.height_mm,
    )
    return shape, {
        "bore_diameter_mm": p.bore_diameter_mm,
        "geometry": "through_bored_standoff",
        "outer_diameter_mm": p.outer_diameter_mm,
        "volume_mm3": float(shape.val().Volume()),
    }


def _port_cutout(cq: Any, node: PortCutoutNode) -> tuple[Any, dict[str, Any]]:
    p = node.parameters
    plane = "XY" if p.axis.endswith("z") else "YZ" if p.axis.endswith("x") else "XZ"
    profile = cq.Workplane(plane, origin=p.center_mm).rect(p.width_mm, p.height_mm)
    shape = profile.extrude(p.depth_mm / 2.0, both=True, combine=False)
    if p.corner_radius_mm:
        extrusion_axis = p.axis[-1].upper()
        shape = shape.edges(f"|{extrusion_axis}").fillet(p.corner_radius_mm)
    return shape, {
        "axis": p.axis,
        "corner_radius_mm": p.corner_radius_mm,
        "cutter_bbox_mm": _bbox(shape),
        "cutter_volume_mm3": float(shape.val().Volume()),
        "geometry": "rounded_rectangular_prism",
    }


def _ring(cq: Any, node: TongueGrooveLipNode) -> tuple[Any, dict[str, Any]]:
    p = node.parameters
    clearance = p.radial_clearance_mm if p.role == "groove" else 0.0
    outer_width = p.outer_width_mm + 2.0 * clearance
    outer_depth = p.outer_depth_mm + 2.0 * clearance
    inner_width = p.outer_width_mm - 2.0 * p.lip_width_mm - 2.0 * clearance
    inner_depth = p.outer_depth_mm - 2.0 * p.lip_width_mm - 2.0 * clearance
    outer = (
        cq.Workplane("XY", origin=p.center_mm)
        .rect(outer_width, outer_depth)
        .extrude(p.height_mm, combine=False)
    )
    inner = (
        cq.Workplane("XY", origin=p.center_mm)
        .rect(inner_width, inner_depth)
        .extrude(p.height_mm, combine=False)
    )
    shape = outer.cut(inner)
    return shape, {
        "geometry": "rectangular_mating_ring",
        "inner_depth_mm": inner_depth,
        "inner_width_mm": inner_width,
        "outer_depth_mm": outer_depth,
        "outer_width_mm": outer_width,
        "radial_clearance_mm": clearance,
        "role": p.role,
        "volume_mm3": float(shape.val().Volume()),
    }


def _hex_prism(cq: Any, center: tuple[float, float], radius: float, z: float, depth: float) -> Any:
    points = [
        (
            center[0] + radius * math.cos(math.radians(60 * index)),
            center[1] + radius * math.sin(math.radians(60 * index)),
        )
        for index in range(6)
    ]
    return (
        cq.Workplane("XY", origin=(0, 0, z))
        .polyline(points)
        .close()
        .extrude(depth, combine=False)
    )


def _hex_panel(cq: Any, node: HexPanelNode) -> tuple[Any, dict[str, Any]]:
    p = node.parameters
    usable_width = p.width_mm - 2.0 * p.border_mm
    usable_height = p.height_mm - 2.0 * p.border_mm
    radius = p.hex_flat_mm / math.sqrt(3.0)
    if usable_width < 2.0 * radius or usable_height < p.hex_flat_mm:
        raise FeatureHelperBackendError(
            "hex_panel_too_small",
            "panel interior cannot contain one complete hex opening",
            path=f"features[{node.id}].parameters.border_mm",
        )
    panel = (
        cq.Workplane("XY", origin=p.center_mm)
        .rect(p.width_mm, p.height_mm)
        .extrude(p.thickness_mm, combine=False)
    )
    x_min = p.center_mm[0] - usable_width / 2.0 + radius
    x_max = p.center_mm[0] + usable_width / 2.0 - radius
    y_min = p.center_mm[1] - usable_height / 2.0 + p.hex_flat_mm / 2.0
    y_max = p.center_mm[1] + usable_height / 2.0 - p.hex_flat_mm / 2.0
    pitch_x = 1.5 * radius + p.web_mm
    pitch_y = p.hex_flat_mm + p.web_mm
    cutters: list[Any] = []
    column = 0
    x = x_min
    while x <= x_max + 1.0e-9:
        y = y_min + (pitch_y / 2.0 if column % 2 else 0.0)
        while y <= y_max + 1.0e-9:
            cutters.append(
                _hex_prism(
                    cq,
                    (x, y),
                    radius,
                    p.center_mm[2] - 0.01,
                    p.thickness_mm + 0.02,
                )
            )
            y += pitch_y
        column += 1
        x += pitch_x
    if not cutters:
        raise FeatureHelperBackendError(
            "hex_panel_empty",
            "hex layout produced no complete openings",
            path=f"features[{node.id}].parameters",
        )
    cutter = cutters[0]
    for item in cutters[1:]:
        cutter = cutter.union(item)
    result = panel.cut(cutter)
    panel_volume = p.width_mm * p.height_mm * p.thickness_mm
    removed_volume = panel_volume - float(result.val().Volume())
    open_area_ratio = removed_volume / panel_volume
    if open_area_ratio + 1.0e-9 < p.minimum_open_area_ratio:
        raise FeatureHelperBackendError(
            "open_area_below_minimum",
            (
                f"measured open-area ratio {open_area_ratio:.6f} is below "
                f"the required {p.minimum_open_area_ratio:.6f}"
            ),
            path=f"features[{node.id}].parameters.minimum_open_area_ratio",
        )
    return result, {
        "geometry": "perforated_hex_panel",
        "hex_count": len(cutters),
        "measured_open_area_mm2": removed_volume / p.thickness_mm,
        "measured_open_area_ratio": open_area_ratio,
        "panel_area_mm2": p.width_mm * p.height_mm,
        "removed_volume_mm3": removed_volume,
        "volume_mm3": float(result.val().Volume()),
    }


def build_helper_geometry(cq: Any, node: ContractIIINode) -> tuple[Any, dict[str, Any]]:
    """Build one geometry-producing Contract III node."""

    if isinstance(node, BossNode):
        return _boss(cq, node)
    if isinstance(node, HexPanelNode):
        return _hex_panel(cq, node)
    if isinstance(node, PortCutoutNode):
        return _port_cutout(cq, node)
    if isinstance(node, TongueGrooveLipNode):
        return _ring(cq, node)
    if isinstance(node, StandoffNode):
        return _standoff(cq, node)
    raise FeatureHelperBackendError(
        "invalid_helper_dispatch",
        f"{node.kind!r} is not a geometry-producing helper",
        path=f"features[{node.id}].kind",
    )


def _collision(
    cq: Any,
    *,
    component: str,
    feature_id: str,
    feature_shape: Any,
    pcb_id: str,
    pcb_shape: Any,
    tolerance_mm3: float,
) -> dict[str, Any] | None:
    common = _workplane(cq, feature_shape).intersect(_workplane(cq, pcb_shape))
    value = common.val()
    volume = float(value.Volume()) if value is not None else 0.0
    if volume <= tolerance_mm3:
        return None
    center = value.Center()
    return {
        "bbox_mm": _bbox(common),
        "centroid_mm": [float(center.x), float(center.y), float(center.z)],
        "component": component,
        "feature_id": feature_id,
        "pcb_id": pcb_id,
        "volume_mm3": volume,
    }


def interference_check(
    cq: Any,
    node: InterferenceCheckNode,
    raw_outputs: Mapping[str, Any],
) -> dict[str, Any]:
    """Measure exact common solids for base/lid features against a PCB box."""

    p = node.parameters
    pcb = p.pcb
    pcb_shape = (
        cq.Workplane("XY")
        .box(*pcb.size_mm, centered=(True, True, True), combine=False)
        .translate(pcb.center_mm)
    )
    collisions: list[dict[str, Any]] = []
    for component, feature_ids in (
        ("base", p.base_feature_ids),
        ("lid", p.lid_feature_ids),
    ):
        for index, feature_id in enumerate(feature_ids):
            feature_shape = raw_outputs.get(feature_id)
            if feature_shape is None:
                raise FeatureHelperBackendError(
                    "missing_reference",
                    f"interference check references unknown feature {feature_id!r}",
                    path=(
                        f"features[{node.id}].parameters.{component}_feature_ids[{index}]"
                    ),
                )
            record = _collision(
                cq,
                component=component,
                feature_id=feature_id,
                feature_shape=feature_shape,
                pcb_id=pcb.id,
                pcb_shape=pcb_shape,
                tolerance_mm3=p.tolerance_mm3,
            )
            if record is not None:
                collisions.append(record)
    return {
        "checked_feature_count": len(p.base_feature_ids) + len(p.lid_feature_ids),
        "collision_count": len(collisions),
        "collisions": collisions,
        "method": "opencascade_solid_common_volume",
        "passed": not collisions,
        "pcb": {
            "bbox_mm": _bbox(pcb_shape),
            "id": pcb.id,
            "volume_mm3": float(pcb_shape.val().Volume()),
        },
        "status": "pass" if not collisions else "collision",
        "tolerance_mm3": p.tolerance_mm3,
    }


__all__ = [
    "FeatureHelperBackendError",
    "build_helper_geometry",
    "interference_check",
]
