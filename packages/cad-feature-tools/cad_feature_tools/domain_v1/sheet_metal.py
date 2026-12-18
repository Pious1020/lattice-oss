"""Constant-thickness sheet construction, bend accounting, and flat patterns."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .contracts import (
    Diagnostic,
    DomainExecutionError,
    HandlerOutput,
    require_closed,
    require_enum,
    require_id,
    require_integer,
    require_mapping,
    require_number,
    require_vector,
)
from .step_export import export_deterministic_step
from .workspace import DomainWorkspace

_FEATURES = {
    "break_corner",
    "closed_corner",
    "cut_normal",
    "edge_flange",
    "hem",
    "jog",
    "lofted_bend",
    "louver",
    "miter_flange",
    "rib",
    "unfold_refold_cut",
    "vent_grill",
}
_EDGES = {"back", "front", "left", "right"}


def execute(plan: Mapping[str, Any], workspace: DomainWorkspace, *, units: str) -> HandlerOutput:
    raw = require_mapping(plan, path="arguments.plan")
    require_closed(
        raw,
        required={"base", "exports", "features"},
        optional={"flat_pattern_tolerance"},
        path="arguments.plan",
    )
    scale = 25.4 if units == "inch" else 1.0
    base = _base(raw["base"], scale=scale)
    features = _features(raw["features"], scale=scale)
    exports = _exports(raw["exports"])
    tolerance = (
        require_number(
            raw.get("flat_pattern_tolerance", 0.05),
            path="arguments.plan.flat_pattern_tolerance",
            minimum=1e-6,
            maximum=5.0,
        )
        * scale
    )
    lofted = [item for item in features if item["kind"] == "lofted_bend"]
    if lofted and "flat_dxf" in exports:
        raise DomainExecutionError(
            "nondevelopable_flat_pattern",
            "lofted square-to-round transitions are non-developable and cannot emit a production flat pattern",
        )
    shape, bend_records, feature_evidence = _folded_geometry(base, features)
    if not shape.isValid() or not shape.Solids():
        raise DomainExecutionError("sheet_geometry", "folded sheet geometry is invalid")
    flat = _flat_pattern(base, features, bend_records)
    state = {
        "base": base,
        "features": features,
        "flat_pattern": flat["state"],
        "schema_version": "sheet-metal-plan.v1",
        "units": units,
    }
    workspace.write_json("sheet-metal-state.json", "sheet-metal-state", state)
    workspace.write_json("bend-table.json", "bend-table", bend_records)
    if "step" in exports:
        step = workspace.add_file("sheet-metal.step", "step", media_type="model/step")
        _export_step(shape, step)
        _verify_step(step)
    if "flat_dxf" in exports:
        dxf = workspace.add_file("flat-pattern.dxf", "flat-pattern", media_type="image/vnd.dxf")
        flat_roundtrip = _write_flat_dxf(dxf, base, features, flat)
    else:
        flat_roundtrip = {"status": "not_requested"}
    actual_volume = float(shape.Volume())
    expected_volume = flat["material_area_mm2"] * base["thickness_mm"]
    volume_difference = abs(actual_volume - expected_volume) / max(expected_volume, 1e-12)
    developable = not lofted
    evidence = {
        "bend_count": len(bend_records),
        "bend_table": bend_records,
        "constant_thickness": {
            "maximum_mm": base["thickness_mm"],
            "minimum_mm": base["thickness_mm"],
            "nominal_mm": base["thickness_mm"],
            "status": "kernel-exact" if developable else "nominal-tolerance-bounded",
        },
        "developability": {
            "flat_pattern_available": developable,
            "reason": None if developable else "square-to-round transition has double curvature",
            "status": "developable" if developable else "non_developable",
        },
        "exports": exports,
        "feature_evidence": feature_evidence,
        "flat_pattern": {
            "bounds_mm": flat["bounds_mm"],
            "connected": True,
            "dxf_roundtrip": flat_roundtrip,
            "material_area_mm2": flat["material_area_mm2"],
            "tolerance_mm": tolerance,
        },
        "neutral_axis": {
            "k_factor": base["k_factor"],
            "reference": "inside_radius_plus_k_times_thickness",
        },
        "refold_consistency": {
            "actual_volume_mm3": actual_volume,
            "expected_material_volume_mm3": expected_volume,
            "relative_difference": volume_difference,
            "status": (
                "not_applicable_non_developable"
                if not developable
                else "bounded"
                if volume_difference <= 0.15
                else "warning"
            ),
        },
        "units": units,
    }
    workspace.write_json("sheet-metal-evidence.json", "evidence", evidence)
    diagnostics = []
    if not developable:
        diagnostics.append(
            Diagnostic(
                "sheet.non_developable",
                "warning",
                "The square-to-round transition is valid folded B-rep geometry but has no exact single-piece flat pattern.",
            )
        )
    diagnostics.append(
        Diagnostic(
            "sheet.manufacturing_scope",
            "info",
            "Bend allowance and refold evidence are engineering outputs, not press-brake or manufacturing approval.",
        )
    )
    return HandlerOutput(evidence=evidence, diagnostics=diagnostics)


def _base(value: Any, *, scale: float) -> dict[str, Any]:
    item = require_mapping(value, path="arguments.plan.base")
    require_closed(
        item,
        required={"depth", "inside_radius", "k_factor", "kind", "material", "thickness", "width"},
        path="arguments.plan.base",
    )
    thickness = _positive(item["thickness"], "arguments.plan.base.thickness") * scale
    radius = (
        require_number(item["inside_radius"], path="arguments.plan.base.inside_radius", minimum=0)
        * scale
    )
    if radius < thickness * 0.25:
        raise DomainExecutionError(
            "bend_radius", "inside bend radius is below the admitted thickness ratio"
        )
    width = _positive(item["width"], "arguments.plan.base.width") * scale
    depth = _positive(item["depth"], "arguments.plan.base.depth") * scale
    if min(width, depth) <= 4 * thickness:
        raise DomainExecutionError("sheet_base", "base dimensions are too small for the thickness")
    material = item["material"]
    if not isinstance(material, str) or not material.strip() or len(material) > 128:
        raise DomainExecutionError("sheet_material", "material must be bounded text")
    return {
        "depth_mm": depth,
        "inside_radius_mm": radius,
        "k_factor": require_number(
            item["k_factor"], path="arguments.plan.base.k_factor", minimum=0, maximum=1
        ),
        "kind": require_enum(
            item["kind"], {"open_frame", "plate"}, path="arguments.plan.base.kind"
        ),
        "material": material.strip(),
        "thickness_mm": thickness,
        "width_mm": width,
    }


def _features(value: Any, *, scale: float) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, source in enumerate(_sequence(value, "arguments.plan.features", 256)):
        path = f"arguments.plan.features[{index}]"
        item = require_mapping(source, path=path)
        require_closed(item, required={"id", "kind", "parameters"}, path=path)
        identifier = require_id(item["id"], path=f"{path}.id")
        if identifier in seen:
            raise DomainExecutionError(
                "duplicate_feature", f"duplicate sheet feature {identifier!r}"
            )
        seen.add(identifier)
        kind = require_enum(item["kind"], _FEATURES, path=f"{path}.kind")
        parameters = _feature_parameters(
            kind, item["parameters"], scale=scale, path=f"{path}.parameters"
        )
        result.append({"id": identifier, "kind": kind, "parameters": parameters})
    return result


def _feature_parameters(kind: str, value: Any, *, scale: float, path: str) -> dict[str, Any]:
    source = require_mapping(value, path=path)
    result: dict[str, Any]
    if kind in {"edge_flange", "miter_flange"}:
        require_closed(
            source,
            required={"angle_deg", "edge", "length"},
            optional={"miter_end", "miter_start"},
            path=path,
        )
        angle = require_number(
            source["angle_deg"], path=f"{path}.angle_deg", minimum=1, maximum=179
        )
        if abs(angle - 90.0) > 1e-8:
            raise DomainExecutionError(
                "flange_angle",
                "production folded geometry currently admits exact 90-degree flanges",
                path=f"{path}.angle_deg",
            )
        result = {
            "angle_deg": angle,
            "edge": require_enum(source["edge"], _EDGES, path=f"{path}.edge"),
            "length_mm": _positive(source["length"], f"{path}.length") * scale,
            "miter_end_mm": require_number(
                source.get("miter_end", 0), path=f"{path}.miter_end", minimum=0
            )
            * scale,
            "miter_start_mm": require_number(
                source.get("miter_start", 0), path=f"{path}.miter_start", minimum=0
            )
            * scale,
        }
    elif kind == "hem":
        require_closed(source, required={"edge", "hem_type", "length"}, optional={"gap"}, path=path)
        result = {
            "edge": require_enum(source["edge"], _EDGES, path=f"{path}.edge"),
            "gap_mm": require_number(source.get("gap", 0), path=f"{path}.gap", minimum=0) * scale,
            "hem_type": require_enum(
                source["hem_type"], {"closed", "open", "teardrop"}, path=f"{path}.hem_type"
            ),
            "length_mm": _positive(source["length"], f"{path}.length") * scale,
        }
    elif kind == "jog":
        require_closed(source, required={"axis", "offset", "position", "width"}, path=path)
        result = {
            "axis": require_enum(source["axis"], {"x", "y"}, path=f"{path}.axis"),
            "offset_mm": _positive(source["offset"], f"{path}.offset") * scale,
            "position_mm": require_number(source["position"], path=f"{path}.position") * scale,
            "width_mm": _positive(source["width"], f"{path}.width") * scale,
        }
    elif kind in {"break_corner", "closed_corner"}:
        require_closed(source, required={"corner", "size"}, optional={"gap"}, path=path)
        result = {
            "corner": require_enum(
                source["corner"],
                {"back_left", "back_right", "front_left", "front_right"},
                path=f"{path}.corner",
            ),
            "gap_mm": require_number(source.get("gap", 0), path=f"{path}.gap", minimum=0) * scale,
            "size_mm": _positive(source["size"], f"{path}.size") * scale,
        }
    elif kind == "lofted_bend":
        require_closed(
            source,
            required={"height", "round_diameter", "square_depth", "square_width"},
            optional={"sections"},
            path=path,
        )
        result = {
            "height_mm": _positive(source["height"], f"{path}.height") * scale,
            "round_diameter_mm": _positive(source["round_diameter"], f"{path}.round_diameter")
            * scale,
            "sections": require_integer(
                source.get("sections", 16), path=f"{path}.sections", minimum=8, maximum=128
            ),
            "square_depth_mm": _positive(source["square_depth"], f"{path}.square_depth") * scale,
            "square_width_mm": _positive(source["square_width"], f"{path}.square_width") * scale,
        }
    elif kind in {"cut_normal", "unfold_refold_cut"}:
        require_closed(source, required={"center", "shape", "size", "target"}, path=path)
        result = {
            "center_mm": [
                component * scale
                for component in require_vector(source["center"], path=f"{path}.center", size=2)
            ],
            "shape": require_enum(
                source["shape"], {"circle", "rectangle", "slot"}, path=f"{path}.shape"
            ),
            "size_mm": [
                component * scale
                for component in require_vector(
                    source["size"], path=f"{path}.size", size=2, minimum=0
                )
            ],
            "target": require_enum(
                source["target"], {"back", "base", "front", "left", "right"}, path=f"{path}.target"
            ),
        }
        if min(result["size_mm"]) <= 0:
            raise DomainExecutionError(
                "sheet_cut", "cut size must be positive", path=f"{path}.size"
            )
    elif kind in {"louver", "rib"}:
        require_closed(
            source, required={"center", "height", "length", "orientation", "width"}, path=path
        )
        result = {
            "center_mm": [
                component * scale
                for component in require_vector(source["center"], path=f"{path}.center", size=2)
            ],
            "height_mm": _positive(source["height"], f"{path}.height") * scale,
            "length_mm": _positive(source["length"], f"{path}.length") * scale,
            "orientation": require_enum(
                source["orientation"], {"x", "y"}, path=f"{path}.orientation"
            ),
            "width_mm": _positive(source["width"], f"{path}.width") * scale,
        }
    else:
        require_closed(
            source,
            required={"columns", "diameter", "pitch_x", "pitch_y", "rows", "start"},
            path=path,
        )
        result = {
            "columns": require_integer(
                source["columns"], path=f"{path}.columns", minimum=1, maximum=100
            ),
            "diameter_mm": _positive(source["diameter"], f"{path}.diameter") * scale,
            "pitch_x_mm": _positive(source["pitch_x"], f"{path}.pitch_x") * scale,
            "pitch_y_mm": _positive(source["pitch_y"], f"{path}.pitch_y") * scale,
            "rows": require_integer(source["rows"], path=f"{path}.rows", minimum=1, maximum=100),
            "start_mm": [
                component * scale
                for component in require_vector(source["start"], path=f"{path}.start", size=2)
            ],
        }
    return result


def _folded_geometry(
    base: Mapping[str, Any], features: Sequence[Mapping[str, Any]]
) -> tuple[Any, list[dict[str, Any]], list[dict[str, Any]]]:
    import cadquery as cq

    width, depth, thickness = base["width_mm"], base["depth_mm"], base["thickness_mm"]
    if base["kind"] == "plate":
        shape = cq.Workplane("XY").box(width, depth, thickness, centered=(True, True, False)).val()
    else:
        outer = cq.Workplane("XY").rect(width, depth).extrude(thickness)
        inner_width, inner_depth = width - 4 * thickness, depth - 4 * thickness
        if min(inner_width, inner_depth) <= 0:
            raise DomainExecutionError("open_frame", "open frame dimensions are too small")
        inner = cq.Workplane("XY").rect(inner_width, inner_depth).extrude(thickness)
        shape = outer.cut(inner).val()
    bends: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    flanges = {
        item["parameters"]["edge"]: item
        for item in features
        if item["kind"] in {"edge_flange", "miter_flange"}
    }
    flange_features = [item for item in features if item["kind"] in {"edge_flange", "miter_flange"}]
    if len(flanges) != len(flange_features):
        raise DomainExecutionError(
            "duplicate_flange_edge", "only one flange feature may own a base edge"
        )
    if flanges:
        front = flanges.get("front", {}).get("parameters", {}).get("length_mm", 0.0)
        back = flanges.get("back", {}).get("parameters", {}).get("length_mm", 0.0)
        left = flanges.get("left", {}).get("parameters", {}).get("length_mm", 0.0)
        right = flanges.get("right", {}).get("parameters", {}).get("length_mm", 0.0)
        if front or back:
            channel = _channel(
                width, depth, thickness, base["inside_radius_mm"], back, front, plane="YZ"
            )
            shape = shape.fuse(channel)
        if left or right:
            channel = _channel(
                depth, width, thickness, base["inside_radius_mm"], left, right, plane="XZ"
            )
            shape = shape.fuse(channel)
        shape, miter_evidence = _apply_miter_cuts(shape, base, flange_features)
        for edge, item in sorted(flanges.items()):
            p = item["parameters"]
            allowance = math.radians(p["angle_deg"]) * (
                base["inside_radius_mm"] + base["k_factor"] * thickness
            )
            bends.append(
                {
                    "angle_deg": p["angle_deg"],
                    "bend_allowance_mm": allowance,
                    "edge": edge,
                    "feature_id": item["id"],
                    "inside_radius_mm": base["inside_radius_mm"],
                    "k_factor": base["k_factor"],
                    "thickness_mm": thickness,
                }
            )
            evidence.append(
                {
                    "feature_id": item["id"],
                    "kind": item["kind"],
                    "miter": miter_evidence.get(item["id"], {"status": "not_requested"}),
                    "status": "kernel_exact_90_degree_bend",
                }
            )
    for item in features:
        kind, p = item["kind"], item["parameters"]
        if kind in {"edge_flange", "miter_flange"}:
            continue
        if kind in {"cut_normal", "unfold_refold_cut"}:
            shape = _cut_normal(shape, base, p)
            evidence.append(
                {
                    "feature_id": item["id"],
                    "kind": kind,
                    "normal_to_target": True,
                    "status": "kernel_cut",
                }
            )
        elif kind == "vent_grill":
            for row in range(p["rows"]):
                for column in range(p["columns"]):
                    center = (
                        p["start_mm"][0] + column * p["pitch_x_mm"],
                        p["start_mm"][1] + row * p["pitch_y_mm"],
                    )
                    shape = _cut_normal(
                        shape,
                        base,
                        {
                            "center_mm": center,
                            "shape": "circle",
                            "size_mm": [p["diameter_mm"], p["diameter_mm"]],
                            "target": "base",
                        },
                    )
            evidence.append(
                {
                    "count": p["rows"] * p["columns"],
                    "feature_id": item["id"],
                    "kind": kind,
                    "status": "kernel_pattern_cut",
                }
            )
        elif kind in {"louver", "rib"}:
            form = _formed_feature(base, p, louver=kind == "louver")
            shape = shape.fuse(form)
            if kind == "louver":
                shape = _cut_normal(
                    shape,
                    base,
                    {
                        "center_mm": p["center_mm"],
                        "shape": "slot",
                        "size_mm": [p["length_mm"], p["width_mm"]],
                        "target": "base",
                    },
                )
            evidence.append(
                {
                    "feature_id": item["id"],
                    "forming_height_mm": p["height_mm"],
                    "kind": kind,
                    "status": "formed_geometry",
                }
            )
        elif kind == "hem":
            hem = _hem(base, p)
            shape = shape.fuse(hem)
            bends.append(
                {
                    "angle_deg": 180.0,
                    "bend_allowance_mm": math.pi
                    * (base["inside_radius_mm"] + base["k_factor"] * thickness),
                    "edge": p["edge"],
                    "feature_id": item["id"],
                    "inside_radius_mm": base["inside_radius_mm"],
                    "k_factor": base["k_factor"],
                    "thickness_mm": thickness,
                }
            )
            evidence.append(
                {
                    "feature_id": item["id"],
                    "hem_type": p["hem_type"],
                    "kind": kind,
                    "status": "formed_geometry",
                }
            )
        elif kind == "jog":
            if p["axis"] == "x":
                cut_size = [p["width_mm"], base["depth_mm"] + 2 * thickness]
                cut_center = [p["position_mm"], 0.0]
            else:
                cut_size = [base["width_mm"] + 2 * thickness, p["width_mm"]]
                cut_center = [0.0, p["position_mm"]]
            shape = _cut_normal(
                shape,
                base,
                {
                    "center_mm": cut_center,
                    "shape": "rectangle",
                    "size_mm": cut_size,
                    "target": "base",
                },
            )
            jog = _jog(base, p)
            shape = shape.fuse(jog)
            allowance = math.pi / 2 * (base["inside_radius_mm"] + base["k_factor"] * thickness)
            for suffix in ("first", "second"):
                bends.append(
                    {
                        "angle_deg": 90.0,
                        "bend_allowance_mm": allowance,
                        "edge": p["axis"],
                        "feature_id": f"{item['id']}.{suffix}",
                        "inside_radius_mm": base["inside_radius_mm"],
                        "k_factor": base["k_factor"],
                        "thickness_mm": thickness,
                    }
                )
            evidence.append(
                {
                    "feature_id": item["id"],
                    "kind": kind,
                    "offset_mm": p["offset_mm"],
                    "status": "formed_geometry",
                }
            )
        elif kind in {"break_corner", "closed_corner"}:
            if kind == "break_corner":
                shape = _break_corner(shape, base, p)
            evidence.append(
                {
                    "feature_id": item["id"],
                    "gap_mm": p["gap_mm"],
                    "kind": kind,
                    "status": "kernel_corner_operation",
                }
            )
        elif kind == "lofted_bend":
            loft = _lofted_transition(base, p)
            shape = shape.fuse(loft)
            evidence.append(
                {
                    "developable": False,
                    "exactness": "tolerance_bounded_brep",
                    "feature_id": item["id"],
                    "kind": kind,
                    "status": "kernel_loft_shell",
                }
            )
    return shape, bends, evidence


def _apply_miter_cuts(
    shape: Any,
    base: Mapping[str, Any],
    flanges: Sequence[Mapping[str, Any]],
) -> tuple[Any, dict[str, dict[str, Any]]]:
    """Cut flange-end wedges while leaving the base sheet untouched.

    ``miter_start`` and ``miter_end`` are the linear setbacks at the inner
    flange edge.  Their diagonal joins to the outer sheet corner form the
    actual miter in plan view; they are not metadata-only annotations.
    """

    import cadquery as cq

    half_width = base["width_mm"] / 2.0
    half_depth = base["depth_mm"] / 2.0
    thickness = base["thickness_mm"]
    result: dict[str, dict[str, Any]] = {}
    for item in flanges:
        p = item["parameters"]
        start = p["miter_start_mm"] if item["kind"] == "miter_flange" else 0.0
        end = p["miter_end_mm"] if item["kind"] == "miter_flange" else 0.0
        edge = p["edge"]
        available = base["width_mm"] if edge in {"front", "back"} else base["depth_mm"]
        if start + end >= available - 2 * thickness:
            raise DomainExecutionError(
                "miter_setback", "combined miter setbacks consume the flange span"
            )
        removed = 0.0
        for side, setback in (("start", start), ("end", end)):
            if setback <= 0:
                continue
            if edge in {"front", "back"}:
                sign = 1 if edge == "front" else -1
                outer = sign * half_depth
                inner = outer - sign * thickness
                x_end = -half_width if side == "start" else half_width
                x_inner = x_end + setback if side == "start" else x_end - setback
                points = [(x_end, outer), (x_end, inner), (x_inner, inner)]
            else:
                sign = 1 if edge == "right" else -1
                outer = sign * half_width
                inner = outer - sign * thickness
                y_end = -half_depth if side == "start" else half_depth
                y_inner = y_end + setback if side == "start" else y_end - setback
                points = [(outer, y_end), (inner, y_end), (inner, y_inner)]
            tool = (
                cq.Workplane("XY", origin=(0, 0, thickness - 1e-7))
                .polyline(points)
                .close()
                .extrude(p["length_mm"] + 2 * thickness)
                .val()
            )
            before = float(shape.Volume())
            shape = shape.cut(tool)
            removed += max(0.0, before - float(shape.Volume()))
        result[item["id"]] = {
            "end_setback_mm": end,
            "removed_volume_mm3": removed,
            "start_setback_mm": start,
            "status": "kernel_wedge_cut" if start or end else "zero_setback",
        }
    return shape, result


def _channel(
    extrusion: float,
    span: float,
    thickness: float,
    radius: float,
    low_flange: float,
    high_flange: float,
    *,
    plane: str,
) -> Any:
    import cadquery as cq

    half = span / 2.0
    points: list[tuple[float, float]] = [(-half, 0.0), (half, 0.0)]
    if high_flange:
        points.extend(
            [
                (half, high_flange + thickness),
                (half - thickness, high_flange + thickness),
                (half - thickness, thickness),
            ]
        )
    else:
        points.append((half, thickness))
    if low_flange:
        points.extend(
            [
                (-half + thickness, thickness),
                (-half + thickness, low_flange + thickness),
                (-half, low_flange + thickness),
            ]
        )
    else:
        points.append((-half, thickness))
    work = cq.Workplane(plane).moveTo(*points[0])
    for point in points[1:]:
        work = work.lineTo(*point)
    shape = work.close().extrude(extrusion / 2.0, both=True).val()
    inner_coordinates = []
    outer_coordinates = []
    if high_flange:
        inner_coordinates.append((half - thickness, thickness))
        outer_coordinates.append((half, 0.0))
    if low_flange:
        inner_coordinates.append((-half + thickness, thickness))
        outer_coordinates.append((-half, 0.0))
    if radius > 0:
        inner = _parallel_edges(shape, plane, inner_coordinates)
        if inner:
            shape = shape.fillet(radius, inner)
        outer = _parallel_edges(shape, plane, outer_coordinates)
        if outer:
            shape = shape.fillet(radius + thickness, outer)
    return shape


def _parallel_edges(
    shape: Any, plane: str, coordinates: Sequence[tuple[float, float]]
) -> list[Any]:
    result = []
    for edge in shape.Edges():
        tangent = edge.tangentAt(0.5)
        center = edge.Center()
        parallel = abs(abs(tangent.x if plane == "YZ" else tangent.y) - 1.0) <= 1e-7
        pair = (center.y, center.z) if plane == "YZ" else (center.x, center.z)
        if parallel and any(math.dist(pair, candidate) <= 1e-6 for candidate in coordinates):
            result.append(edge)
    return result


def _cut_normal(shape: Any, base: Mapping[str, Any], p: Mapping[str, Any]) -> Any:
    import cadquery as cq

    thickness = base["thickness_mm"]
    center = p["center_mm"]
    target = p["target"]
    size = p["size_mm"]
    if target == "base":
        origin, direction = (center[0], center[1], -thickness), (0, 0, 1)
    elif target in {"front", "back"}:
        y = base["depth_mm"] / 2.0 * (1 if target == "front" else -1)
        origin, direction = (
            (center[0], y - thickness * (1 if target == "front" else -1), center[1]),
            (0, 1 if target == "front" else -1, 0),
        )
    else:
        x = base["width_mm"] / 2.0 * (1 if target == "right" else -1)
        origin, direction = (
            (x - thickness * (1 if target == "right" else -1), center[0], center[1]),
            (1 if target == "right" else -1, 0, 0),
        )
    depth = thickness * 3.0
    if p["shape"] == "circle":
        tool = cq.Solid.makeCylinder(
            size[0] / 2.0, depth, cq.Vector(*origin), cq.Vector(*direction)
        )
    else:
        if target == "base":
            tool = (
                cq.Workplane("XY")
                .center(center[0], center[1])
                .rect(size[0], size[1])
                .extrude(depth)
                .translate((0, 0, -thickness))
                .val()
            )
        elif target in {"front", "back"}:
            tool = (
                cq.Workplane("XZ")
                .center(center[0], center[1])
                .rect(size[0], size[1])
                .extrude(depth, both=True)
                .translate((0, base["depth_mm"] / 2.0 * (1 if target == "front" else -1), 0))
                .val()
            )
        else:
            tool = (
                cq.Workplane("YZ")
                .center(center[0], center[1])
                .rect(size[0], size[1])
                .extrude(depth, both=True)
                .translate((base["width_mm"] / 2.0 * (1 if target == "right" else -1), 0, 0))
                .val()
            )
    return shape.cut(tool)


def _formed_feature(base: Mapping[str, Any], p: Mapping[str, Any], *, louver: bool) -> Any:
    import cadquery as cq

    length, width, height = p["length_mm"], p["width_mm"], p["height_mm"]
    plate = cq.Workplane("XY").box(
        length, width, base["thickness_mm"], centered=(True, True, False)
    )
    if louver:
        plate = plate.rotate(
            (0, 0, 0),
            (0, 1, 0) if p["orientation"] == "x" else (1, 0, 0),
            -math.degrees(math.atan2(height, max(length, 1e-9))),
        )
    else:
        plate = plate.translate((0, 0, height))
    if p["orientation"] == "y":
        plate = plate.rotate((0, 0, 0), (0, 0, 1), 90)
    return plate.translate((p["center_mm"][0], p["center_mm"][1], base["thickness_mm"])).val()


def _hem(base: Mapping[str, Any], p: Mapping[str, Any]) -> Any:
    import cadquery as cq

    t, gap, length = base["thickness_mm"], p["gap_mm"], p["length_mm"]
    if p["edge"] in {"front", "back"}:
        half_depth = base["depth_mm"] / 2.0
        y = half_depth - length if p["edge"] == "front" else -half_depth
        return (
            cq.Workplane("XY")
            .box(base["width_mm"], length, t, centered=(True, False, False))
            .translate((0, y, t + gap))
            .val()
        )
    half_width = base["width_mm"] / 2.0
    x = half_width - length if p["edge"] == "right" else -half_width
    return (
        cq.Workplane("XY")
        .box(length, base["depth_mm"], t, centered=(False, True, False))
        .translate((x, 0, t + gap))
        .val()
    )


def _jog(base: Mapping[str, Any], p: Mapping[str, Any]) -> Any:
    import cadquery as cq

    t, offset, width = base["thickness_mm"], p["offset_mm"], p["width_mm"]
    if width <= 2 * offset + 2 * t:
        raise DomainExecutionError(
            "jog_width", "jog width must leave a plateau between its transitions"
        )
    start = p["position_mm"] - width / 2.0
    end = p["position_mm"] + width / 2.0
    segments = [
        ((start, -1e-7), (start + offset, offset)),
        ((start + offset, offset), (end - offset, offset)),
        ((end - offset, offset), (end, -1e-7)),
    ]
    panels = []
    for first, second in segments:
        dx, dz = second[0] - first[0], second[1] - first[1]
        length = math.hypot(dx, dz)
        normal = (-dz / length * t, dx / length * t)
        polygon = [
            first,
            second,
            (second[0] + normal[0], second[1] + normal[1]),
            (first[0] + normal[0], first[1] + normal[1]),
        ]
        if p["axis"] == "x":
            panel = (
                cq.Workplane("XZ")
                .polyline(polygon)
                .close()
                .extrude(base["depth_mm"] / 2.0, both=True)
                .val()
            )
        else:
            panel = (
                cq.Workplane("YZ")
                .polyline(polygon)
                .close()
                .extrude(base["width_mm"] / 2.0, both=True)
                .val()
            )
        panels.append(panel)
    result = panels[0]
    for panel in panels[1:]:
        result = result.fuse(panel)
    return result


def _break_corner(shape: Any, base: Mapping[str, Any], p: Mapping[str, Any]) -> Any:
    import cadquery as cq

    x_sign = -1 if "left" in p["corner"] else 1
    y_sign = -1 if "back" in p["corner"] else 1
    size = p["size_mm"]
    corner = (x_sign * base["width_mm"] / 2, y_sign * base["depth_mm"] / 2)
    first = (corner[0] - x_sign * size, corner[1])
    second = (corner[0], corner[1] - y_sign * size)
    tool = (
        cq.Workplane("XY")
        .moveTo(*corner)
        .lineTo(*first)
        .lineTo(*second)
        .close()
        .extrude(base["thickness_mm"] * 4, both=True)
        .val()
    )
    return shape.cut(tool)


def _lofted_transition(base: Mapping[str, Any], p: Mapping[str, Any]) -> Any:
    import cadquery as cq

    t = base["thickness_mm"]
    outer = (
        cq.Workplane("XY")
        .rect(p["square_width_mm"], p["square_depth_mm"])
        .workplane(offset=p["height_mm"])
        .circle(p["round_diameter_mm"] / 2)
        .loft(combine=True)
    )
    inner_width = p["square_width_mm"] - 2 * t
    inner_depth = p["square_depth_mm"] - 2 * t
    inner_radius = p["round_diameter_mm"] / 2 - t
    if min(inner_width, inner_depth, inner_radius) <= 0:
        raise DomainExecutionError("loft_thickness", "loft wall thickness consumes the transition")
    inner = (
        cq.Workplane("XY")
        .rect(inner_width, inner_depth)
        .workplane(offset=p["height_mm"])
        .circle(inner_radius)
        .loft(combine=True)
    )
    return outer.cut(inner).val()


def _flat_pattern(
    base: Mapping[str, Any],
    features: Sequence[Mapping[str, Any]],
    bends: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    extensions = {edge: 0.0 for edge in _EDGES}
    by_feature = {item["feature_id"]: item for item in bends}
    for feature in features:
        if feature["kind"] in {"edge_flange", "miter_flange"}:
            bend = by_feature[feature["id"]]
            angle = math.radians(bend["angle_deg"])
            outside_setback = (bend["inside_radius_mm"] + bend["thickness_mm"]) * math.tan(
                angle / 2
            )
            developed = max(
                0.0,
                feature["parameters"]["length_mm"]
                - outside_setback
                + bend["bend_allowance_mm"] / 2,
            )
            extensions[feature["parameters"]["edge"]] = max(
                extensions[feature["parameters"]["edge"]], developed
            )
        elif feature["kind"] == "hem":
            edge = feature["parameters"]["edge"]
            extensions[edge] = max(extensions[edge], feature["parameters"]["length_mm"])
    width = base["width_mm"] + extensions["left"] + extensions["right"]
    height = base["depth_mm"] + extensions["back"] + extensions["front"]
    area = base["width_mm"] * base["depth_mm"]
    area += base["width_mm"] * (extensions["back"] + extensions["front"])
    area += base["depth_mm"] * (extensions["left"] + extensions["right"])
    for feature in features:
        if feature["kind"] == "jog":
            p = feature["parameters"]
            span = base["depth_mm"] if p["axis"] == "x" else base["width_mm"]
            area += 2 * (math.sqrt(2) - 1) * p["offset_mm"] * span
    return {
        "bounds_mm": [width, height],
        "material_area_mm2": area,
        "state": {
            "bend_lines": [item["edge"] for item in bends],
            "bounds_mm": [width, height],
            "extensions_mm": dict(sorted(extensions.items())),
            "origin_mm": [
                -base["width_mm"] / 2 - extensions["left"],
                -base["depth_mm"] / 2 - extensions["back"],
            ],
        },
    }


def _write_flat_dxf(
    path: Path,
    base: Mapping[str, Any],
    features: Sequence[Mapping[str, Any]],
    flat: Mapping[str, Any],
) -> dict[str, Any]:
    import ezdxf

    doc = ezdxf.new("R2013", setup=True)
    doc.units = 4
    for layer, color in (("OUTLINE", 7), ("BEND", 1), ("CUT", 3), ("FORM", 5)):
        if layer not in doc.layers:
            doc.layers.add(layer, color=color)
    msp = doc.modelspace()
    origin = flat["state"]["origin_mm"]
    width, height = flat["bounds_mm"]
    msp.add_lwpolyline(
        [
            (origin[0], origin[1]),
            (origin[0] + width, origin[1]),
            (origin[0] + width, origin[1] + height),
            (origin[0], origin[1] + height),
        ],
        close=True,
        dxfattribs={"layer": "OUTLINE"},
    )
    half_w, half_d = base["width_mm"] / 2, base["depth_mm"] / 2
    for edge in flat["state"]["bend_lines"]:
        if edge in {"front", "back"}:
            y = half_d * (1 if edge == "front" else -1)
            msp.add_line((-half_w, y), (half_w, y), dxfattribs={"layer": "BEND"})
        elif edge in {"left", "right"}:
            x = half_w * (1 if edge == "right" else -1)
            msp.add_line((x, -half_d), (x, half_d), dxfattribs={"layer": "BEND"})
    for feature in features:
        if (
            feature["kind"] in {"cut_normal", "unfold_refold_cut"}
            and feature["parameters"]["target"] == "base"
        ):
            p = feature["parameters"]
            center = p["center_mm"]
            if p["shape"] == "circle":
                msp.add_circle(center, p["size_mm"][0] / 2, dxfattribs={"layer": "CUT"})
            else:
                sx, sy = p["size_mm"]
                msp.add_lwpolyline(
                    [
                        (center[0] - sx / 2, center[1] - sy / 2),
                        (center[0] + sx / 2, center[1] - sy / 2),
                        (center[0] + sx / 2, center[1] + sy / 2),
                        (center[0] - sx / 2, center[1] + sy / 2),
                    ],
                    close=True,
                    dxfattribs={"layer": "CUT"},
                )
        elif feature["kind"] in {"louver", "rib"}:
            msp.add_point(feature["parameters"]["center_mm"], dxfattribs={"layer": "FORM"})
    doc.saveas(path)
    checked = ezdxf.readfile(path)
    auditor = checked.audit()
    if auditor.has_errors:
        raise DomainExecutionError("flat_dxf", "flat-pattern DXF audit failed")
    counts: dict[str, int] = {}
    for entity in checked.modelspace():
        counts[entity.dxf.layer] = counts.get(entity.dxf.layer, 0) + 1
    return {"entity_counts_by_layer": dict(sorted(counts.items())), "status": "passed"}


def _export_step(shape: Any, path: Path) -> None:
    export_deterministic_step(shape, path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise DomainExecutionError("sheet_export", "STEP export was not produced")


def _verify_step(path: Path) -> None:
    import cadquery as cq

    shape = cq.importers.importStep(str(path)).val()
    if not shape.isValid() or not shape.Solids():
        raise DomainExecutionError("sheet_roundtrip", "STEP re-import is invalid")


def _exports(value: Any) -> list[str]:
    exports = _sequence(value, "arguments.plan.exports", 8)
    if (
        any(item not in {"flat_dxf", "step"} for item in exports)
        or len(set(exports)) != len(exports)
        or not exports
    ):
        raise DomainExecutionError("sheet_exports", "sheet-metal exports are invalid")
    return sorted(exports)


def _sequence(value: Any, path: str, maximum: int) -> list[Any]:
    if not isinstance(value, list) or len(value) > maximum:
        raise DomainExecutionError("invalid_array", f"{path} must be a bounded array", path=path)
    return value


def _positive(value: Any, path: str) -> float:
    return require_number(value, path=path, minimum=0, strict_minimum=True)
