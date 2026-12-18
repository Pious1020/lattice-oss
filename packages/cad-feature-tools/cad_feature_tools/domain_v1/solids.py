"""Reusable CadQuery/OpenCascade solid modeling families."""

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
    require_sha256,
    require_vector,
    sha256_file,
)
from .step_export import export_deterministic_step
from .workspace import DomainWorkspace

_BASE_KINDS = {
    "box",
    "cone",
    "cylinder",
    "extrude",
    "import_body",
    "loft",
    "revolve",
    "sphere",
    "sprocket",
    "sweep",
    "torus",
}
_FEATURE_KINDS = {
    "boolean",
    "edge_finish",
    "hole",
    "mirror",
    "pattern",
    "rib",
    "scale",
    "semantic_selector",
    "shell",
    "thread",
    "translate_rotate",
}


def execute(
    plan: Mapping[str, Any],
    workspace: DomainWorkspace,
    *,
    units: str,
    resolved_inputs: Mapping[str, Path] | None = None,
) -> HandlerOutput:
    raw = require_mapping(plan, path="arguments.plan")
    require_closed(
        raw,
        required={"bodies", "exports"},
        optional={"construction_geometry", "selectors"},
        path="arguments.plan",
    )
    bodies_raw = _sequence(raw["bodies"], path="arguments.plan.bodies", maximum=64)
    if not bodies_raw:
        raise DomainExecutionError("solid_bodies", "solid plan requires at least one body")
    construction = _construction(raw.get("construction_geometry", []))
    selector_library = _selector_library(raw.get("selectors", []))
    normalized_bodies: list[dict[str, Any]] = []
    shapes: list[Any] = []
    body_evidence: list[dict[str, Any]] = []
    for index, body_raw in enumerate(bodies_raw):
        body = require_mapping(body_raw, path=f"arguments.plan.bodies[{index}]")
        require_closed(
            body,
            required={"id", "base"},
            optional={"features", "material", "metadata", "name"},
            path=f"arguments.plan.bodies[{index}]",
        )
        body_id = require_id(body["id"], path=f"arguments.plan.bodies[{index}].id")
        base = _base(body["base"], path=f"arguments.plan.bodies[{index}].base")
        features = _features(
            body.get("features", []), path=f"arguments.plan.bodies[{index}].features"
        )
        shape, base_evidence = _make_base(
            base,
            units=units,
            resolved_inputs=resolved_inputs or {},
        )
        feature_evidence: list[dict[str, Any]] = []
        for feature in features:
            shape, evidence = _apply_feature(
                shape,
                feature,
                selector_library=selector_library,
                scale=25.4 if units == "inch" else 1.0,
            )
            feature_evidence.append(evidence)
        _require_valid_solid(shape, body_id)
        shapes.append(shape)
        normalized_bodies.append(
            {
                "base": base,
                "features": features,
                "id": body_id,
                "material": body.get("material"),
                "metadata": body.get("metadata", {}),
                "name": str(body.get("name", body_id))[:200],
            }
        )
        body_evidence.append(
            {
                "base": base_evidence,
                "body_id": body_id,
                "features": feature_evidence,
                "measurements": _measure_shape(shape),
                "topology": _topology(shape),
            }
        )
    exports = _exports(raw["exports"])
    compound = _compound(shapes)
    solid_count = sum(len(shape.val().Solids()) for shape in shapes)
    state = {
        "bodies": normalized_bodies,
        "construction_geometry": construction,
        "schema_version": "solid-plan.v1",
        "selectors": list(selector_library.values()),
        "units": units,
    }
    workspace.write_json("solid-state.json", "solid_state", state)
    if "step" in exports:
        step_path = workspace.add_file("model.step", "step", media_type="model/step")
        _export(compound, step_path, "STEP")
        _verify_step(step_path, expected_solids=solid_count)
    if "stl" in exports:
        stl_path = workspace.add_file("model.stl", "stl", media_type="model/stl")
        _export(compound, stl_path, "STL")
    evidence = {
        "bodies": body_evidence,
        "body_count": len(shapes),
        "exports": exports,
        "kernel": _kernel_versions(),
        "multi_body": solid_count > 1,
        "roundtrip": {"step_reimport": "passed" if "step" in exports else "not_requested"},
        "solid_count": solid_count,
        "units": units,
    }
    workspace.write_json("solid-evidence.json", "evidence", evidence)
    return HandlerOutput(
        evidence=evidence,
        diagnostics=[
            Diagnostic(
                "solid.topology_semantics",
                "info",
                "Topology evidence uses semantic geometry fingerprints; kernel indexes are diagnostic-only and never accepted as selectors.",
            )
        ],
    )


def _sequence(value: Any, *, path: str, maximum: int) -> list[Any]:
    if not isinstance(value, list) or len(value) > maximum:
        raise DomainExecutionError("invalid_array", f"{path} must be a bounded array", path=path)
    return value


def _base(value: Any, *, path: str) -> dict[str, Any]:
    item = require_mapping(value, path=path)
    require_closed(
        item,
        required={"kind", "parameters"},
        optional={"id"},
        path=path,
    )
    kind = require_enum(item["kind"], _BASE_KINDS, path=f"{path}.kind")
    parameters = require_mapping(item["parameters"], path=f"{path}.parameters")
    return {
        "id": require_id(item.get("id", f"base-{kind}"), path=f"{path}.id"),
        "kind": kind,
        "parameters": _validate_base_parameters(kind, parameters, path=f"{path}.parameters"),
    }


def _validate_base_parameters(kind: str, source: dict[str, Any], *, path: str) -> dict[str, Any]:
    required: set[str]
    optional: set[str]
    if kind == "box":
        required, optional = {"length", "width", "height"}, {"centered", "origin"}
    elif kind == "cylinder":
        required, optional = {"radius", "height"}, {"angle_deg", "axis", "origin"}
    elif kind == "cone":
        required, optional = {"bottom_radius", "top_radius", "height"}, {"axis", "origin"}
    elif kind == "sphere":
        required, optional = {"radius"}, {"angle_deg", "origin"}
    elif kind == "torus":
        required, optional = {"major_radius", "minor_radius"}, {"angle_deg", "origin"}
    elif kind in {"extrude", "revolve"}:
        required, optional = (
            {"profile"},
            {"angle_deg", "axis_end", "axis_start", "both", "distance", "taper_deg"},
        )
        required |= {"distance"} if kind == "extrude" else {"angle_deg"}
    elif kind == "sweep":
        required, optional = {"path", "profile"}, {"frenet", "transition"}
    elif kind == "loft":
        required, optional = {"sections"}, {"ruled"}
    elif kind == "import_body":
        required, optional = {"artifact_id", "sha256", "format"}, set()
    else:  # sprocket
        required, optional = (
            {"teeth", "pitch", "roller_diameter", "thickness", "bore_diameter"},
            {"clearance", "hub_diameter", "hub_thickness", "interface", "tooth_style"},
        )
    require_closed(source, required=required, optional=optional, path=path)
    return dict(source)


def _features(value: Any, *, path: str) -> list[dict[str, Any]]:
    result = []
    seen: set[str] = set()
    for index, raw in enumerate(_sequence(value, path=path, maximum=256)):
        item = require_mapping(raw, path=f"{path}[{index}]")
        require_closed(item, required={"id", "kind", "parameters"}, path=f"{path}[{index}]")
        identifier = require_id(item["id"], path=f"{path}[{index}].id")
        if identifier in seen:
            raise DomainExecutionError("duplicate_feature", f"duplicate feature {identifier!r}")
        seen.add(identifier)
        kind = require_enum(item["kind"], _FEATURE_KINDS, path=f"{path}[{index}].kind")
        parameters = require_mapping(item["parameters"], path=f"{path}[{index}].parameters")
        _validate_feature_parameters(kind, parameters, path=f"{path}[{index}].parameters")
        result.append({"id": identifier, "kind": kind, "parameters": dict(parameters)})
    return result


def _validate_feature_parameters(kind: str, source: dict[str, Any], *, path: str) -> None:
    specifications: dict[str, tuple[set[str], set[str]]] = {
        "boolean": ({"operation", "tool"}, set()),
        "edge_finish": ({"operation", "distance", "selector"}, {"second_distance"}),
        "hole": (
            {"hole_type", "diameter", "depth", "positions"},
            {
                "counterbore_depth",
                "counterbore_diameter",
                "countersink_angle_deg",
                "countersink_diameter",
                "through",
            },
        ),
        "mirror": ({"plane"}, {"base_point", "union"}),
        "pattern": (
            {"pattern_type", "count"},
            {"angle_deg", "axis", "center", "count_y", "fuse", "spacing", "spacing_y"},
        ),
        "rib": ({"height", "path", "thickness"}, {"draft_deg"}),
        "scale": ({"factors"}, {"origin"}),
        "semantic_selector": ({"selector"}, set()),
        "shell": ({"remove_face_selector", "thickness"}, {"direction", "join"}),
        "thread": (
            {"diameter", "length", "pitch", "representation", "thread_type"},
            {"handedness", "origin", "thread_height"},
        ),
        "translate_rotate": (set(), {"axis_end", "axis_start", "rotation_deg", "translation"}),
    }
    required, optional = specifications[kind]
    if kind == "hole":
        hole_type = require_enum(
            source.get("hole_type"),
            {"counterbore", "countersink", "simple"},
            path=f"{path}.hole_type",
        )
        if hole_type == "counterbore":
            required |= {"counterbore_depth", "counterbore_diameter"}
        elif hole_type == "countersink":
            required |= {"countersink_angle_deg", "countersink_diameter"}
        optional = {"through"}
    elif kind == "pattern":
        pattern_type = require_enum(
            source.get("pattern_type"), {"circular", "linear"}, path=f"{path}.pattern_type"
        )
        if pattern_type == "linear":
            required |= {"spacing"}
            optional = {"count_y", "fuse", "spacing_y"}
        else:
            optional = {"angle_deg", "axis", "center", "fuse"}
    require_closed(source, required=required, optional=optional, path=path)


def _construction(value: Any) -> list[dict[str, Any]]:
    result = []
    for index, raw in enumerate(
        _sequence(value, path="arguments.plan.construction_geometry", maximum=128)
    ):
        item = require_mapping(raw, path=f"arguments.plan.construction_geometry[{index}]")
        require_closed(
            item,
            required={"id", "kind", "origin", "direction"},
            path=f"arguments.plan.construction_geometry[{index}]",
        )
        result.append(
            {
                "direction": list(
                    require_vector(
                        item["direction"],
                        path=f"arguments.plan.construction_geometry[{index}].direction",
                        size=3,
                    )
                ),
                "id": require_id(
                    item["id"], path=f"arguments.plan.construction_geometry[{index}].id"
                ),
                "kind": require_enum(
                    item["kind"],
                    {"axis", "plane"},
                    path=f"arguments.plan.construction_geometry[{index}].kind",
                ),
                "origin": list(
                    require_vector(
                        item["origin"],
                        path=f"arguments.plan.construction_geometry[{index}].origin",
                        size=3,
                    )
                ),
            }
        )
    return result


def _selector_library(value: Any) -> dict[str, dict[str, Any]]:
    result = {}
    for index, raw in enumerate(_sequence(value, path="arguments.plan.selectors", maximum=256)):
        item = require_mapping(raw, path=f"arguments.plan.selectors[{index}]")
        identifier = require_id(item.get("id"), path=f"arguments.plan.selectors[{index}].id")
        if any(key in item for key in {"index", "kernel_index", "face_index", "edge_index"}):
            raise DomainExecutionError(
                "transient_selector", "kernel indexes are forbidden selector inputs"
            )
        result[identifier] = dict(item)
    return result


def _make_base(
    base: dict[str, Any],
    *,
    units: str,
    resolved_inputs: Mapping[str, Path],
) -> tuple[Any, dict[str, Any]]:
    import cadquery as cq

    p = base["parameters"]
    scale = 25.4 if units == "inch" else 1.0
    kind = base["kind"]
    if kind == "box":
        length, width, height = (
            _positive(p[name], f"base.{name}") * scale for name in ("length", "width", "height")
        )
        origin = _vec3(p.get("origin", [0, 0, 0]), "base.origin", scale=scale)
        shape = cq.Workplane("XY", origin=origin).box(
            length, width, height, centered=(True, True, bool(p.get("centered", False)))
        )
    elif kind == "cylinder":
        radius = _positive(p["radius"], "base.radius") * scale
        height = _positive(p["height"], "base.height") * scale
        origin = _vec3(p.get("origin", [0, 0, 0]), "base.origin", scale=scale)
        axis = _unit(p.get("axis", [0, 0, 1]), "base.axis")
        native = cq.Solid.makeCylinder(
            radius, height, cq.Vector(*origin), cq.Vector(*axis), float(p.get("angle_deg", 360))
        )
        shape = cq.Workplane("XY").newObject([native])
    elif kind == "cone":
        bottom = _positive(p["bottom_radius"], "base.bottom_radius") * scale
        top = require_number(p["top_radius"], path="base.top_radius", minimum=0) * scale
        height = _positive(p["height"], "base.height") * scale
        origin = _vec3(p.get("origin", [0, 0, 0]), "base.origin", scale=scale)
        axis = _unit(p.get("axis", [0, 0, 1]), "base.axis")
        shape = cq.Workplane("XY").newObject(
            [cq.Solid.makeCone(bottom, top, height, cq.Vector(*origin), cq.Vector(*axis))]
        )
    elif kind == "sphere":
        radius = _positive(p["radius"], "base.radius") * scale
        origin = _vec3(p.get("origin", [0, 0, 0]), "base.origin", scale=scale)
        shape = cq.Workplane("XY").newObject(
            [
                cq.Solid.makeSphere(
                    radius,
                    cq.Vector(*origin),
                    angleDegrees1=-90,
                    angleDegrees2=90,
                    angleDegrees3=float(p.get("angle_deg", 360)),
                )
            ]
        )
    elif kind == "torus":
        major = _positive(p["major_radius"], "base.major_radius") * scale
        minor = _positive(p["minor_radius"], "base.minor_radius") * scale
        if minor >= major:
            raise DomainExecutionError(
                "torus_radius", "minor radius must be less than major radius"
            )
        origin = _vec3(p.get("origin", [0, 0, 0]), "base.origin", scale=scale)
        shape = cq.Workplane("XY").newObject(
            [
                cq.Solid.makeTorus(
                    major,
                    minor,
                    cq.Vector(*origin),
                    angleDegrees2=float(p.get("angle_deg", 360)),
                )
            ]
        )
    elif kind == "extrude":
        profile = _profile(cq, p["profile"], scale=scale)
        shape = profile.extrude(
            _positive(p["distance"], "base.distance") * scale,
            both=bool(p.get("both", False)),
            taper=float(p.get("taper_deg", 0)),
        )
    elif kind == "revolve":
        profile = _profile(cq, p["profile"], scale=scale)
        start = tuple(
            value * scale
            for value in require_vector(p.get("axis_start", [0, 0]), path="base.axis_start", size=2)
        )
        end = tuple(
            value * scale
            for value in require_vector(p.get("axis_end", [0, 1]), path="base.axis_end", size=2)
        )
        shape = profile.revolve(
            require_number(
                p["angle_deg"], path="base.angle_deg", minimum=0, maximum=360, strict_minimum=True
            ),
            axisStart=start,
            axisEnd=end,
        )
    elif kind == "sweep":
        profile = require_mapping(p["profile"], path="base.profile")
        if set(profile) != {"type", "radius"} or profile["type"] != "circle":
            raise DomainExecutionError(
                "sweep_profile", "sweep currently requires a closed circle profile"
            )
        points = [
            _vec3(point, f"base.path[{index}]", scale=scale)
            for index, point in enumerate(_sequence(p["path"], path="base.path", maximum=128))
        ]
        if len(points) < 2:
            raise DomainExecutionError("sweep_path", "sweep path requires at least two points")
        wire = cq.Wire.makePolygon([cq.Vector(*point) for point in points], close=False)
        path = cq.Workplane("XY").newObject([wire])
        tangent = (cq.Vector(*points[1]) - cq.Vector(*points[0])).normalized()
        reference = (
            cq.Vector(0, 0, 1) if abs(tangent.dot(cq.Vector(0, 0, 1))) < 0.9 else cq.Vector(1, 0, 0)
        )
        x_direction = reference.cross(tangent).normalized()
        profile_plane = cq.Plane(
            origin=points[0],
            xDir=x_direction.toTuple(),
            normal=tangent.toTuple(),
        )
        shape = (
            cq.Workplane(profile_plane)
            .circle(_positive(profile["radius"], "base.profile.radius") * scale)
            .sweep(
                path,
                isFrenet=bool(p.get("frenet", False)),
                transition=require_enum(
                    p.get("transition", "transformed"),
                    {"right", "round", "transformed"},
                    path="base.transition",
                ),
            )
        )
    elif kind == "loft":
        sections = _sequence(p["sections"], path="base.sections", maximum=64)
        if len(sections) < 2:
            raise DomainExecutionError("loft_sections", "loft requires at least two sections")
        workplane = None
        previous_z = 0.0
        for index, raw_section in enumerate(sections):
            section = require_mapping(raw_section, path=f"base.sections[{index}]")
            require_closed(section, required={"z", "profile"}, path=f"base.sections[{index}]")
            z = require_number(section["z"], path=f"base.sections[{index}].z") * scale
            if workplane is None:
                workplane = _profile(cq, section["profile"], scale=scale, origin_z=z)
            else:
                workplane = workplane.workplane(offset=z - previous_z)
                workplane = _profile_on_workplane(workplane, section["profile"], scale=scale)
            previous_z = z
        shape = workplane.loft(ruled=bool(p.get("ruled", False)), combine=False)
    elif kind == "import_body":
        artifact_id = require_id(p["artifact_id"], path="base.artifact_id")
        expected = require_sha256(p["sha256"], path="base.sha256")
        source = resolved_inputs.get(artifact_id)
        if (
            source is None
            or not source.is_file()
            or source.is_symlink()
            or sha256_file(source) != expected
        ):
            raise DomainExecutionError(
                "import_binding", "import artifact is unavailable or hash-mismatched"
            )
        format_name = require_enum(p["format"], {"step", "iges"}, path="base.format")
        shape = (
            cq.importers.importStep(str(source))
            if format_name == "step"
            else _import_iges(cq, source)
        )
    else:
        shape, transmission = _sprocket(cq, p, scale=scale)
        return shape, transmission
    return shape, {"kind": kind, "mode": "kernel_exact", "units_scaled_to_mm": scale}


def _apply_feature(
    shape: Any,
    feature: dict[str, Any],
    *,
    selector_library: Mapping[str, dict[str, Any]],
    scale: float,
) -> tuple[Any, dict[str, Any]]:
    import cadquery as cq

    kind = feature["kind"]
    p = feature["parameters"]
    evidence: dict[str, Any] = {"feature_id": feature["id"], "kind": kind}
    if kind == "hole":
        positions = [
            tuple(value * scale for value in require_vector(point, path="hole.positions", size=2))
            for point in _sequence(p["positions"], path="hole.positions", maximum=256)
        ]
        diameter = _positive(p["diameter"], "hole.diameter") * scale
        depth = _positive(p["depth"], "hole.depth") * scale
        hole_type = require_enum(
            p["hole_type"], {"counterbore", "countersink", "simple"}, path="hole.hole_type"
        )
        work = shape.faces(">Z").workplane().pushPoints(positions)
        if hole_type == "counterbore":
            work = work.cboreHole(
                diameter,
                _positive(p["counterbore_diameter"], "hole.counterbore_diameter") * scale,
                _positive(p["counterbore_depth"], "hole.counterbore_depth") * scale,
                depth=None if p.get("through", False) else depth,
            )
        elif hole_type == "countersink":
            work = work.cskHole(
                diameter,
                _positive(p["countersink_diameter"], "hole.countersink_diameter") * scale,
                require_number(
                    p["countersink_angle_deg"],
                    path="hole.countersink_angle_deg",
                    minimum=0,
                    maximum=180,
                    strict_minimum=True,
                ),
                depth=None if p.get("through", False) else depth,
            )
        else:
            work = work.hole(diameter, depth=None if p.get("through", False) else depth)
        shape = work
        evidence.update(
            hole_type=hole_type,
            diameter_mm=diameter,
            count=len(positions),
            positions_mm=positions,
            through=bool(p.get("through", False)),
        )
    elif kind == "shell":
        selector = _selector(p["remove_face_selector"], selector_library)
        faces = _resolve(shape, selector, topology_type="face")
        thickness = _positive(p["thickness"], "shell.thickness") * scale
        direction = require_enum(
            p.get("direction", "inward"), {"inward", "outward"}, path="shell.direction"
        )
        signed = -thickness if direction == "inward" else thickness
        shape = shape.newObject(list(faces)).shell(
            signed,
            kind=require_enum(p.get("join", "arc"), {"arc", "intersection"}, path="shell.join"),
        )
        evidence.update(direction=direction, removed_face_count=len(faces), thickness_mm=thickness)
    elif kind == "edge_finish":
        selector = _selector(p["selector"], selector_library)
        edges = _resolve(shape, selector, topology_type="edge")
        distance = _positive(p["distance"], "edge_finish.distance") * scale
        operation = require_enum(
            p["operation"], {"chamfer", "fillet"}, path="edge_finish.operation"
        )
        shape = (
            shape.newObject(list(edges)).fillet(distance)
            if operation == "fillet"
            else shape.newObject(list(edges)).chamfer(
                distance,
                None
                if p.get("second_distance") is None
                else _positive(p["second_distance"], "edge_finish.second_distance") * scale,
            )
        )
        evidence.update(operation=operation, selected_edge_count=len(edges), distance_mm=distance)
    elif kind == "boolean":
        tool_spec = require_mapping(p["tool"], path="boolean.tool")
        tool_base = {
            "id": f"{feature['id']}.tool",
            "kind": require_enum(
                tool_spec.get("kind"),
                _BASE_KINDS - {"import_body", "sprocket"},
                path="boolean.tool.kind",
            ),
            "parameters": require_mapping(
                tool_spec.get("parameters"), path="boolean.tool.parameters"
            ),
        }
        tool_base["parameters"] = _validate_base_parameters(
            tool_base["kind"], tool_base["parameters"], path="boolean.tool.parameters"
        )
        tool, _ = _make_base(
            tool_base,
            units="inch" if scale == 25.4 else "mm",
            resolved_inputs={},
        )
        operation = require_enum(
            p["operation"], {"cut", "intersect", "union"}, path="boolean.operation"
        )
        shape = (
            shape.cut(tool)
            if operation == "cut"
            else shape.intersect(tool)
            if operation == "intersect"
            else shape.union(tool)
        )
        evidence["operation"] = operation
    elif kind == "rib":
        path = _sequence(p["path"], path="rib.path", maximum=64)
        if len(path) != 2:
            raise DomainExecutionError("rib_path", "rib currently requires a two-point path")
        first = tuple(
            value * scale for value in require_vector(path[0], path="rib.path[0]", size=2)
        )
        second = tuple(
            value * scale for value in require_vector(path[1], path="rib.path[1]", size=2)
        )
        length = math.dist(first, second)
        thickness = _positive(p["thickness"], "rib.thickness") * scale
        height = _positive(p["height"], "rib.height") * scale
        draft = require_number(
            p.get("draft_deg", 0),
            path="rib.draft_deg",
            minimum=0,
            maximum=45,
        )
        top_thickness = thickness - 2 * height * math.tan(math.radians(draft))
        if top_thickness <= 0:
            raise DomainExecutionError("rib_draft", "rib draft consumes the top thickness")
        angle = math.degrees(math.atan2(second[1] - first[1], second[0] - first[0]))
        rib = (
            cq.Workplane("XY")
            .rect(length, thickness)
            .workplane(offset=height)
            .rect(length, top_thickness)
            .loft(combine=True)
            .rotate((0, 0, 0), (0, 0, 1), angle)
            .translate(((first[0] + second[0]) / 2, (first[1] + second[1]) / 2, 0))
        )
        shape = shape.union(rib)
        evidence.update(
            draft_deg=draft,
            height_mm=height,
            length_mm=length,
            thickness_mm=thickness,
            top_thickness_mm=top_thickness,
        )
    elif kind == "thread":
        representation = require_enum(
            p["representation"], {"cosmetic", "modeled"}, path="thread.representation"
        )
        thread_type = require_enum(
            p["thread_type"], {"external", "internal"}, path="thread.thread_type"
        )
        if representation == "cosmetic":
            evidence.update(
                representation="cosmetic", geometry_changed=False, thread_type=thread_type
            )
        else:
            diameter = _positive(p["diameter"], "thread.diameter") * scale
            pitch = _positive(p["pitch"], "thread.pitch") * scale
            length = _positive(p["length"], "thread.length") * scale
            height = (
                _positive(
                    p.get("thread_height", min(0.61343 * pitch / scale, diameter * 0.12 / scale)),
                    "thread.thread_height",
                )
                * scale
            )
            handedness = require_enum(
                p.get("handedness", "right"), {"left", "right"}, path="thread.handedness"
            )
            origin = _vec3(p.get("origin", [0, 0, 0]), "thread.origin", scale=scale)
            root_radius = diameter / 2 - height
            if root_radius <= 0:
                raise DomainExecutionError(
                    "thread_geometry", "thread height exceeds the available radius"
                )
            half_width = pitch * 0.22
            profile_root = root_radius - min(height * 0.05, root_radius * 0.1)
            twist = 360 * length / pitch * (-1 if handedness == "left" else 1)
            thread = (
                cq.Workplane("XY", origin=origin)
                .polyline(
                    [
                        (profile_root, -half_width),
                        (root_radius + height, 0),
                        (profile_root, half_width),
                    ]
                )
                .close()
                .twistExtrude(length, twist, combine=False)
            )
            root = cq.Workplane("XY", origin=origin).circle(root_radius).extrude(length)
            tool = root.union(thread)
            shape = shape.cut(tool) if thread_type == "internal" else shape.union(tool)
            evidence.update(
                diameter_mm=diameter,
                geometry_changed=True,
                handedness=handedness,
                length_mm=length,
                pitch_mm=pitch,
                representation="modeled",
                thread_type=thread_type,
            )
    elif kind == "mirror":
        plane = p["plane"]
        if isinstance(plane, str):
            plane_value: Any = require_enum(plane, {"XY", "XZ", "YZ"}, path="mirror.plane")
        else:
            plane_value = require_vector(plane, path="mirror.plane", size=3)
        base_point = tuple(
            value * scale
            for value in require_vector(
                p.get("base_point", [0, 0, 0]), path="mirror.base_point", size=3
            )
        )
        mirrored = shape.mirror(plane_value, basePointVector=base_point, union=False)
        shape = (
            shape.union(mirrored)
            if p.get("union", True)
            else cq.Workplane("XY").newObject([_compound([shape, mirrored])])
        )
        evidence.update(plane=plane, union=bool(p.get("union", True)))
    elif kind == "scale":
        factors = require_vector(p["factors"], path="scale.factors", size=3, minimum=1e-9)
        origin = tuple(
            value * scale
            for value in require_vector(p.get("origin", [0, 0, 0]), path="scale.origin", size=3)
        )
        if max(factors) - min(factors) <= 1e-12 and all(abs(value) <= 1e-12 for value in origin):
            shape = shape.newObject([item.scale(factors[0]) for item in shape.vals()])
        else:
            matrix = cq.Matrix(
                [
                    [factors[0], 0, 0, origin[0] * (1 - factors[0])],
                    [0, factors[1], 0, origin[1] * (1 - factors[1])],
                    [0, 0, factors[2], origin[2] * (1 - factors[2])],
                    [0, 0, 0, 1],
                ]
            )
            shape = shape.newObject([item.transformGeometry(matrix) for item in shape.vals()])
        evidence.update(factors=factors, exactness="kernel_affine")
    elif kind == "translate_rotate":
        translation = tuple(
            value * scale
            for value in require_vector(
                p.get("translation", [0, 0, 0]),
                path="translate_rotate.translation",
                size=3,
            )
        )
        shape = shape.translate(translation)
        if "rotation_deg" in p:
            start = tuple(
                value * scale
                for value in require_vector(
                    p.get("axis_start", [0, 0, 0]),
                    path="translate_rotate.axis_start",
                    size=3,
                )
            )
            end = tuple(
                value * scale
                for value in require_vector(
                    p.get("axis_end", [0, 0, 1]),
                    path="translate_rotate.axis_end",
                    size=3,
                )
            )
            shape = shape.rotate(
                start,
                end,
                require_number(
                    p["rotation_deg"],
                    path="translate_rotate.rotation_deg",
                    minimum=-36000,
                    maximum=36000,
                ),
            )
        evidence.update(rotation_deg=p.get("rotation_deg", 0), translation_mm=translation)
    elif kind == "pattern":
        pattern_type = require_enum(
            p["pattern_type"], {"circular", "linear"}, path="pattern.pattern_type"
        )
        count = require_integer(p["count"], path="pattern.count", minimum=2, maximum=256)
        originals = [shape.val()]
        instances = []
        if pattern_type == "linear":
            spacing = _positive(p["spacing"], "pattern.spacing") * scale
            count_y = require_integer(
                p.get("count_y", 1), path="pattern.count_y", minimum=1, maximum=256
            )
            spacing_y = (
                _positive(p.get("spacing_y", p["spacing"]), "pattern.spacing_y") * scale
                if count_y > 1
                else 0.0
            )
            for x_index in range(count):
                for y_index in range(count_y):
                    if x_index or y_index:
                        instances.append(
                            shape.val().moved(
                                cq.Location(cq.Vector(x_index * spacing, y_index * spacing_y, 0))
                            )
                        )
        else:
            angle = require_number(
                p.get("angle_deg", 360),
                path="pattern.angle_deg",
                minimum=0,
                maximum=360,
                strict_minimum=True,
            )
            center = tuple(
                value * scale
                for value in require_vector(
                    p.get("center", [0, 0, 0]), path="pattern.center", size=3
                )
            )
            axis = require_vector(p.get("axis", [0, 0, 1]), path="pattern.axis", size=3)
            denominator = count if abs(angle - 360.0) <= 1e-12 else count - 1
            for index in range(1, count):
                instances.append(
                    shape.rotate(
                        center,
                        [center[i] + axis[i] for i in range(3)],
                        angle * index / denominator,
                    ).val()
                )
        combined = cq.Workplane("XY").newObject([*originals, *instances])
        shape = (
            combined.combine()
            if p.get("fuse", False)
            else cq.Workplane("XY").newObject([cq.Compound.makeCompound([*originals, *instances])])
        )
        evidence.update(
            count=count,
            count_y=count_y if pattern_type == "linear" else 1,
            instance_count=1 + len(instances),
            pattern_type=pattern_type,
        )
    else:  # semantic_selector
        selector = _selector(p["selector"], selector_library)
        topology_type = str(selector.get("target_kind", selector.get("topology_type", "face")))
        resolved = _resolve(shape, selector, topology_type=topology_type)
        evidence.update(
            candidate_count=len(resolved),
            selector_id=selector.get("id"),
            topology_type=topology_type,
        )
    _require_valid_solid(shape, feature["id"])
    return shape, evidence


def _profile(cq: Any, value: Any, *, scale: float, origin_z: float = 0.0) -> Any:
    item = require_mapping(value, path="profile")
    require_enum(
        item.get("type"),
        {"annulus", "circle", "polygon", "rectangle", "slot"},
        path="profile.type",
    )
    workplane = cq.Workplane("XY", origin=(0, 0, origin_z))
    return _profile_on_workplane(workplane, item, scale=scale)


def _profile_on_workplane(workplane: Any, item: Any, *, scale: float) -> Any:
    raw = require_mapping(item, path="profile")
    kind = require_enum(
        raw.get("type"), {"annulus", "circle", "polygon", "rectangle", "slot"}, path="profile.type"
    )
    if kind == "rectangle":
        require_closed(
            raw, required={"type", "width", "height"}, optional={"centered"}, path="profile"
        )
        return workplane.rect(
            _positive(raw["width"], "profile.width") * scale,
            _positive(raw["height"], "profile.height") * scale,
            centered=bool(raw.get("centered", True)),
        )
    if kind == "circle":
        require_closed(raw, required={"type", "radius"}, path="profile")
        return workplane.circle(_positive(raw["radius"], "profile.radius") * scale)
    if kind == "annulus":
        require_closed(raw, required={"type", "inner_radius", "outer_radius"}, path="profile")
        inner = _positive(raw["inner_radius"], "profile.inner_radius") * scale
        outer = _positive(raw["outer_radius"], "profile.outer_radius") * scale
        if inner >= outer:
            raise DomainExecutionError(
                "profile_annulus", "inner radius must be less than outer radius"
            )
        return workplane.circle(outer).circle(inner)
    if kind == "slot":
        require_closed(raw, required={"type", "length", "width"}, path="profile")
        return workplane.slot2D(
            _positive(raw["length"], "profile.length") * scale,
            _positive(raw["width"], "profile.width") * scale,
        )
    require_closed(raw, required={"type", "points"}, path="profile")
    points = [
        tuple(value * scale for value in require_vector(point, path="profile.points", size=2))
        for point in _sequence(raw["points"], path="profile.points", maximum=256)
    ]
    if len(points) < 3:
        raise DomainExecutionError(
            "profile_polygon", "polygon profile requires at least three points"
        )
    return workplane.polyline(points).close()


def _sprocket(cq: Any, p: dict[str, Any], *, scale: float) -> tuple[Any, dict[str, Any]]:
    teeth = require_integer(p["teeth"], path="sprocket.teeth", minimum=6, maximum=512)
    pitch = _positive(p["pitch"], "sprocket.pitch") * scale
    roller = _positive(p["roller_diameter"], "sprocket.roller_diameter") * scale
    thickness = _positive(p["thickness"], "sprocket.thickness") * scale
    bore = _positive(p["bore_diameter"], "sprocket.bore_diameter") * scale
    clearance = (
        require_number(p.get("clearance", 0.1), path="sprocket.clearance", minimum=0) * scale
    )
    pitch_radius = pitch / (2 * math.sin(math.pi / teeth))
    outside_radius = pitch_radius + pitch * 0.36
    root_radius = max(bore / 2 + pitch * 0.5, pitch_radius - roller * 0.52)
    body = cq.Workplane("XY").circle(outside_radius).extrude(thickness)
    gaps = None
    gap_radius = roller / 2 + clearance
    for index in range(teeth):
        angle = 2 * math.pi * index / teeth
        x, y = pitch_radius * math.cos(angle), pitch_radius * math.sin(angle)
        gap = cq.Workplane("XY").center(x, y).circle(gap_radius).extrude(thickness)
        gaps = gap if gaps is None else gaps.union(gap)
    body = body.cut(gaps)
    if root_radius < outside_radius:
        body = body.intersect(cq.Workplane("XY").circle(outside_radius).extrude(thickness))
    hub_diameter = (
        require_number(p.get("hub_diameter", bore), path="sprocket.hub_diameter", minimum=bore)
        * scale
    )
    hub_thickness = (
        require_number(
            p.get("hub_thickness", thickness), path="sprocket.hub_thickness", minimum=thickness
        )
        * scale
    )
    if hub_diameter > bore:
        body = body.union(cq.Workplane("XY").circle(hub_diameter / 2).extrude(hub_thickness))
    interface = p.get("interface", {"kind": "round"})
    if not isinstance(interface, Mapping):
        raise DomainExecutionError("sprocket_interface", "sprocket interface must be structured")
    interface_cut, interface_evidence = _sprocket_interface(
        cq,
        dict(interface),
        pilot_diameter=bore,
        height=hub_thickness + 1,
        scale=scale,
    )
    body = body.cut(interface_cut)
    evidence = {
        "bore_diameter_mm": interface_evidence["maximum_diameter_mm"],
        "clearance_mm": clearance,
        "interface": interface_evidence,
        "kind": "sprocket",
        "hub_diameter_mm": hub_diameter,
        "hub_thickness_mm": hub_thickness,
        "outside_diameter_mm": outside_radius * 2,
        "pitch_diameter_mm": pitch / math.sin(math.pi / teeth),
        "pitch_mm": pitch,
        "roller_diameter_mm": roller,
        "teeth": teeth,
        "thickness_mm": thickness,
        "tooth_profile": "roller-pocket analytic profile",
    }
    return body, evidence


def _sprocket_interface(
    cq: Any,
    interface: dict[str, Any],
    *,
    pilot_diameter: float,
    height: float,
    scale: float,
) -> tuple[Any, dict[str, Any]]:
    kind = require_enum(interface.get("kind"), {"keyed", "round", "spline"}, path="sprocket.interface.kind")
    if kind == "round":
        require_closed(
            interface,
            required={"kind"},
            optional={"diameter", "fit_clearance"},
            path="sprocket.interface",
        )
        nominal = (
            _positive(interface["diameter"], "sprocket.interface.diameter") * scale
            if "diameter" in interface
            else pilot_diameter
        )
        fit = (
            require_number(
                interface.get("fit_clearance", 0),
                path="sprocket.interface.fit_clearance",
                minimum=0,
            )
            * scale
        )
        actual = nominal + fit
        return cq.Workplane("XY").circle(actual / 2).extrude(height), {
            "fit_clearance_mm": fit,
            "kind": kind,
            "maximum_diameter_mm": actual,
            "nominal_diameter_mm": nominal,
            "profile": "round",
        }
    if kind == "keyed":
        require_closed(
            interface,
            required={"diameter", "keyway_depth", "keyway_width", "kind"},
            optional={"fit_clearance"},
            path="sprocket.interface",
        )
        nominal = _positive(interface["diameter"], "sprocket.interface.diameter") * scale
        width = _positive(interface["keyway_width"], "sprocket.interface.keyway_width") * scale
        depth = _positive(interface["keyway_depth"], "sprocket.interface.keyway_depth") * scale
        fit = (
            require_number(
                interface.get("fit_clearance", 0),
                path="sprocket.interface.fit_clearance",
                minimum=0,
            )
            * scale
        )
        actual = nominal + fit
        overlap = max(1.0e-3, min(depth * 0.1, 0.05 * scale))
        bore_cut = cq.Workplane("XY").circle(actual / 2).extrude(height)
        slot_cut = (
            cq.Workplane("XY")
            .center(0, actual / 2 + (depth - overlap) / 2)
            .rect(width + fit, depth + overlap)
            .extrude(height)
        )
        return bore_cut.union(slot_cut), {
            "fit_clearance_mm": fit,
            "keyway_depth_mm": depth,
            "keyway_width_mm": width + fit,
            "kind": kind,
            "maximum_diameter_mm": actual + 2 * depth,
            "nominal_diameter_mm": nominal,
            "profile": "round_with_radial_keyway",
        }
    require_closed(
        interface,
        required={"diameter", "kind", "module", "pressure_angle_deg", "teeth"},
        optional={"fit_clearance"},
        path="sprocket.interface",
    )
    nominal = _positive(interface["diameter"], "sprocket.interface.diameter") * scale
    module = _positive(interface["module"], "sprocket.interface.module") * scale
    teeth = require_integer(
        interface["teeth"], path="sprocket.interface.teeth", minimum=3, maximum=512
    )
    pressure_angle = require_number(
        interface["pressure_angle_deg"],
        path="sprocket.interface.pressure_angle_deg",
        minimum=0,
        maximum=90,
        strict_minimum=True,
    )
    fit = (
        require_number(
            interface.get("fit_clearance", 0),
            path="sprocket.interface.fit_clearance",
            minimum=0,
        )
        * scale
    )
    major_radius = (nominal + fit) / 2
    tooth_depth = min(module * 0.55, major_radius * 0.35)
    minor_radius = major_radius - tooth_depth
    if minor_radius <= 0:
        raise DomainExecutionError("sprocket_interface", "spline parameters collapse the bore")
    cut = cq.Workplane("XY").circle(minor_radius).extrude(height)
    half_pitch_angle = math.pi / teeth
    flank_factor = max(0.25, min(0.8, 0.5 + math.tan(math.radians(pressure_angle)) * 0.08))
    for index in range(teeth):
        center_angle = 2 * math.pi * index / teeth
        inner_half = half_pitch_angle * flank_factor * 0.52
        outer_half = half_pitch_angle * flank_factor
        points = [
            (
                (minor_radius - min(0.02 * scale, tooth_depth * 0.05))
                * math.cos(center_angle - inner_half),
                (minor_radius - min(0.02 * scale, tooth_depth * 0.05))
                * math.sin(center_angle - inner_half),
            ),
            (
                major_radius * math.cos(center_angle - outer_half),
                major_radius * math.sin(center_angle - outer_half),
            ),
            (
                major_radius * math.cos(center_angle + outer_half),
                major_radius * math.sin(center_angle + outer_half),
            ),
            (
                (minor_radius - min(0.02 * scale, tooth_depth * 0.05))
                * math.cos(center_angle + inner_half),
                (minor_radius - min(0.02 * scale, tooth_depth * 0.05))
                * math.sin(center_angle + inner_half),
            ),
        ]
        groove = cq.Workplane("XY").polyline(points).close().extrude(height)
        cut = cut.union(groove)
    return cut, {
        "fit_clearance_mm": fit,
        "kind": kind,
        "major_diameter_mm": 2 * major_radius,
        "maximum_diameter_mm": 2 * major_radius,
        "minor_diameter_mm": 2 * minor_radius,
        "module_mm": module,
        "nominal_diameter_mm": nominal,
        "pressure_angle_deg": pressure_angle,
        "profile": "bounded_analytic_internal_spline",
        "teeth": teeth,
    }


def _selector(value: Any, library: Mapping[str, dict[str, Any]]) -> dict[str, Any]:
    if isinstance(value, str):
        if value not in library:
            raise DomainExecutionError("selector_reference", "selector reference is missing")
        return dict(library[value])
    selector = require_mapping(value, path="selector")
    if any(key in selector for key in {"index", "kernel_index", "face_index", "edge_index"}):
        raise DomainExecutionError(
            "transient_selector", "kernel indexes are forbidden selector inputs"
        )
    return selector


def _resolve(shape: Any, selector: Mapping[str, Any], *, topology_type: str) -> tuple[Any, ...]:
    try:
        from cad_generation.topology import resolve_semantic_selector

        normalized = dict(selector)
        normalized.setdefault("id", "inline-selector")
        normalized.setdefault("target_kind", topology_type)
        return tuple(resolve_semantic_selector(shape, normalized).shapes)
    except DomainExecutionError:
        raise
    except Exception as exc:
        code = str(getattr(exc, "code", "selector_resolution"))[:80]
        raise DomainExecutionError(code, exc, path="selector") from exc


def _topology(shape: Any) -> dict[str, Any]:
    try:
        from cad_generation.topology import snapshot_topology

        snapshot = snapshot_topology(shape)
        # Kernel indexes remain internal diagnostics; published topology is semantic only.
        for records in snapshot.values():
            for record in records:
                record.pop("debug_kernel_index", None)
        return snapshot
    except Exception as exc:
        raise DomainExecutionError("topology_snapshot", exc) from exc


def _measure_shape(shape: Any) -> dict[str, Any]:
    value = shape.val()
    box = value.BoundingBox()
    center = value.Center()
    return {
        "area_mm2": float(value.Area()),
        "bounding_box_mm": {
            "maximum": [box.xmax, box.ymax, box.zmax],
            "minimum": [box.xmin, box.ymin, box.zmin],
            "size": [box.xlen, box.ylen, box.zlen],
        },
        "center_of_mass_mm": list(center.toTuple()),
        "solid_count": len(value.Solids()),
        "valid": bool(value.isValid()),
        "volume_mm3": float(value.Volume()),
    }


def _require_valid_solid(shape: Any, identifier: str) -> None:
    value = shape.val()
    if not value.isValid() or not value.Solids() or value.Volume() <= 1e-9:
        raise DomainExecutionError(
            "invalid_solid", f"{identifier} did not produce valid solid geometry"
        )


def _compound(shapes: Sequence[Any]) -> Any:
    import cadquery as cq

    values = [shape.val() if hasattr(shape, "val") else shape for shape in shapes]
    return cq.Compound.makeCompound(values) if len(values) > 1 else values[0]


def _export(shape: Any, path: Path, export_type: str) -> None:
    import cadquery as cq

    try:
        if export_type == "STEP":
            export_deterministic_step(shape, path)
        else:
            cq.exporters.export(shape, str(path), exportType=export_type)
    except Exception as exc:
        raise DomainExecutionError("export_failed", exc) from exc
    if not path.is_file() or path.stat().st_size <= 0:
        raise DomainExecutionError("export_missing", f"{export_type} export is empty")


def _verify_step(path: Path, *, expected_solids: int) -> None:
    import cadquery as cq

    try:
        loaded = cq.importers.importStep(str(path)).val()
    except Exception as exc:
        raise DomainExecutionError("step_reimport", exc) from exc
    if not loaded.isValid() or len(loaded.Solids()) != expected_solids:
        raise DomainExecutionError(
            "step_reimport", "STEP re-import changed solid count or validity"
        )


def _exports(value: Any) -> list[str]:
    values = [
        require_enum(item, {"step", "stl"}, path="arguments.plan.exports")
        for item in _sequence(value, path="arguments.plan.exports", maximum=2)
    ]
    if not values or len(values) != len(set(values)):
        raise DomainExecutionError("exports", "exports must be unique and non-empty")
    return sorted(values)


def _positive(value: Any, path: str) -> float:
    return require_number(value, path=path, minimum=0, strict_minimum=True)


def _vec3(value: Any, path: str, *, scale: float = 1.0) -> tuple[float, float, float]:
    return tuple(component * scale for component in require_vector(value, path=path, size=3))


def _unit(value: Any, path: str) -> tuple[float, float, float]:
    vector = require_vector(value, path=path, size=3)
    length = math.sqrt(sum(component * component for component in vector))
    if length <= 1e-15:
        raise DomainExecutionError("zero_direction", f"{path} must be non-zero")
    return tuple(component / length for component in vector)


def _kernel_versions() -> dict[str, str]:
    import OCP
    import cadquery as cq

    return {"cadquery": str(cq.__version__), "ocp": str(getattr(OCP, "__version__", "unknown"))}


def _import_iges(cq: Any, path: Path) -> Any:
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.IGESControl import IGESControl_Reader

    reader = IGESControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise DomainExecutionError("iges_import", "IGES reader rejected the artifact")
    reader.TransferRoots()
    return cq.Workplane("XY").newObject([cq.Shape(reader.OneShape())])
