"""Directly testable provider for advanced CAD tools 22 through 36."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from assembly_graph import (
    AABB,
    AssemblyKinematics,
    CollisionShape,
    ContactSet,
    JointDefinition,
    JointLimits,
    Sphere,
    first_contact_during_drive,
)

from .construction import construct_axis, construct_plane, construct_point
from .freeform import ControlCage, Selection, Symmetry, edit_form, form_sculpt
from .geometry import Mesh
from .inspection import Body, interference, measure, section_analysis
from .protocol import (
    PROTOCOL_NAMESPACE,
    ExecutionContext,
    ToolDescriptor,
    ToolExecution,
    ToolExecutionError,
    ToolRequest,
    jsonable,
)
from .surfaces import Surface, patch_surface, stitch_surfaces, thicken_surface


def _schema(required: Sequence[str], optional: Sequence[str] = ()) -> Mapping[str, Any]:
    properties = {name: {} for name in (*required, *optional)}
    return {
        "type": "object",
        "required": list(required),
        "properties": properties,
        "additionalProperties": False,
    }


DESCRIPTORS: tuple[ToolDescriptor, ...] = (
    ToolDescriptor(22, "form_sculpt", "freeform", "approximate", _schema(("cage",), ("component_id", "subdivision_level", "symmetry")), "ControlCage", "Catmull-Clark control cage; not a Fusion T-Spline."),
    ToolDescriptor(23, "edit_form", "freeform", "approximate", _schema(("form_node_id", "selection_ids", "operation", "values"), ("selection_kind", "falloff_radius", "preserve_symmetry")), "EditResult", "Undoable cage edit with rollback diagnostics."),
    ToolDescriptor(24, "thicken", "surface", "approximate", _schema(("surface_node_id", "thickness_mm", "direction"), ("tolerance_mm",)), "ThickenResult", "Discrete offset with post-operation topology proof."),
    ToolDescriptor(25, "patch", "surface", "approximate", _schema(("boundary_refs",), ("continuity", "tolerance_mm", "boundary")), "PatchResult", "Planar or discrete non-planar bounded patch with continuity evidence."),
    ToolDescriptor(26, "stitch", "surface", "approximate", _schema(("surface_node_ids", "tolerance_mm")), "StitchResult", "Tolerance-based sewing; watertightness requires topology proof."),
    ToolDescriptor(27, "joint", "assembly", "exact", _schema(("component_a", "component_b", "joint_type", "interface_a", "interface_b"), ("id", "axis", "lower_limit", "upper_limit", "reference_position")), "JointDefinition", "Rigid, revolute, or prismatic relation."),
    ToolDescriptor(28, "as_built_joint", "assembly", "exact", _schema(("component_a", "component_b", "joint_type", "interface_a", "interface_b", "preserve_current_placement"), ("id", "axis", "lower_limit", "upper_limit", "reference_position", "initial_position")), "JointDefinition", "Preserves supplied component placement at the initial position."),
    ToolDescriptor(29, "drive_joints", "assembly", "exact", _schema(("joint_node_id", "start", "stop"), ("assembly", "samples", "duration_s")), "DriveResult", "Deterministic inclusive forward-kinematics samples."),
    ToolDescriptor(30, "contact_sets", "assembly", "approximate", _schema(("component_pairs",), ("id", "excluded_pairs", "groups", "between_groups", "shapes", "drive")), "ContactSet|MotionContactResult", "Broad phase followed by analytic exact checks when supported."),
    ToolDescriptor(31, "measure", "inspection", "inspection_only", _schema(("measurement", "references"), ("density_kg_m3",)), "MeasurementResult", "Typed measurement with method and witness evidence."),
    ToolDescriptor(32, "section_analysis", "inspection", "inspection_only", _schema(("body_refs", "plane_ref"), ("tolerance_mm", "wall_distances")), "SectionResult", "Triangle-plane loops, cavity visibility, wall evidence, and SVG preview."),
    ToolDescriptor(33, "interference", "inspection", "inspection_only", _schema(("component_refs",), ("excluded_pairs", "include_contact_only", "tolerance_mm")), "InterferenceResult", "Contact-only and penetration are reported separately."),
    ToolDescriptor(34, "construct_plane", "construction", "exact", _schema(("method", "references"), ("id", "origin", "normal", "x_axis", "offset_mm", "angle_deg", "point")), "ConstructionPlane", "Reference geometry only."),
    ToolDescriptor(35, "construct_axis", "construction", "exact", _schema(("method", "references"), ("id", "origin", "direction")), "ConstructionAxis", "Reference geometry only."),
    ToolDescriptor(36, "construct_point", "construction", "exact", _schema(("method",), ("id", "references", "coordinates_mm", "position", "tolerance")), "ConstructionPoint", "Reference geometry only."),
)

_BY_ID = {descriptor.tool_id: descriptor for descriptor in DESCRIPTORS}
_BY_NAME = {descriptor.name: descriptor for descriptor in DESCRIPTORS}


class AdvancedCadProvider:
    namespace = PROTOCOL_NAMESPACE

    def descriptors(self) -> tuple[ToolDescriptor, ...]:
        return DESCRIPTORS

    def describe(self, tool: int | str) -> ToolDescriptor:
        try:
            return _BY_ID[tool] if isinstance(tool, int) else _BY_NAME[tool]
        except KeyError as exc:
            raise ValueError(f"unknown advanced CAD tool {tool!r}; expected IDs 22 through 36") from exc

    def execute(
        self,
        request: ToolRequest | int | str,
        arguments: Mapping[str, Any] | None = None,
        *,
        context: ExecutionContext | None = None,
    ) -> ToolExecution:
        descriptor = self.describe(request.tool_id if isinstance(request, ToolRequest) else request)
        if isinstance(request, ToolRequest):
            if arguments is not None:
                raise ValueError("arguments are already carried by ToolRequest")
            normalized_request = request
        else:
            normalized_request = ToolRequest(descriptor.tool_id, dict(arguments or {}))
        context = context or ExecutionContext()
        try:
            _validate_descriptor_arguments(descriptor, normalized_request.arguments)
            handler = getattr(self, f"_tool_{descriptor.tool_id}")
            result = handler(dict(normalized_request.arguments), context)
            if normalized_request.request_id:
                context.bind(normalized_request.request_id, result)
            return ToolExecution(
                normalized_request,
                descriptor,
                "success",
                result,
                _result_evidence(result),
                _result_diagnostics(result),
            )
        except (KeyError, TypeError, ValueError) as exc:
            return ToolExecution(
                normalized_request,
                descriptor,
                "error",
                diagnostics=(f"{type(exc).__name__}: {exc}",),
            )

    def execute_or_raise(
        self,
        request: ToolRequest | int | str,
        arguments: Mapping[str, Any] | None = None,
        *,
        context: ExecutionContext | None = None,
    ) -> Any:
        execution = self.execute(request, arguments, context=context)
        if not execution.ok:
            raise ToolExecutionError(execution)
        return execution.result

    def _tool_22(self, arguments: dict[str, Any], _context: ExecutionContext) -> ControlCage:
        cage = arguments.get("cage", arguments)
        positions, faces = _cage_data(cage)
        symmetry_value = arguments.get("symmetry", cage.get("symmetry", "none") if isinstance(cage, Mapping) else "none")
        symmetry = None if symmetry_value in {None, "none"} else Symmetry(str(symmetry_value))
        return form_sculpt(
            positions,
            faces,
            closed=cage.get("closed") if isinstance(cage, Mapping) else None,
            subdivision_level=int(arguments.get("subdivision_level", cage.get("subdivision_level", 2) if isinstance(cage, Mapping) else 2)),
            symmetry=symmetry,
            vertex_ids=cage.get("vertex_ids") if isinstance(cage, Mapping) else None,
        )

    def _tool_23(self, arguments: dict[str, Any], context: ExecutionContext) -> Any:
        cage = context.resolve(arguments["form_node_id"])
        if not isinstance(cage, ControlCage):
            raise TypeError("form_node_id must resolve to a ControlCage")
        operation = str(arguments["operation"])
        values = arguments["values"]
        selection = Selection(arguments.get("selection_kind", _selection_kind(arguments["selection_ids"])), tuple(arguments["selection_ids"]))
        keyword: dict[str, Any] = {}
        if operation == "translate":
            keyword["translation"] = values
        elif operation == "rotate":
            keyword["rotation_degrees"] = values[0]
            if len(values) == 4:
                keyword["rotation_axis"] = values[1:]
        elif operation == "scale":
            keyword["scale"] = values[0] if len(values) == 1 else values[:3]
        elif operation == "crease":
            keyword["crease_weight"] = values[0]
        else:
            raise ValueError(f"unsupported edit operation {operation!r}")
        if arguments.get("falloff_radius") is not None:
            keyword["falloff"] = "smooth"
            keyword["falloff_steps"] = max(1, round(float(arguments["falloff_radius"])))
        if arguments.get("preserve_symmetry", True):
            return edit_form(cage, selection, **keyword)
        symmetry = cage.symmetry
        cage.symmetry = None
        try:
            return edit_form(cage, selection, **keyword)
        finally:
            cage.symmetry = symmetry

    def _tool_24(self, arguments: dict[str, Any], context: ExecutionContext) -> Any:
        surface = _surface(context.resolve(arguments["surface_node_id"]))
        direction = str(arguments["direction"]).replace("_", "-")
        return thicken_surface(
            surface,
            float(arguments["thickness_mm"]),
            side=direction,
            tolerance=float(arguments.get("tolerance_mm", 1e-6)),
        )

    def _tool_25(self, arguments: dict[str, Any], context: ExecutionContext) -> Any:
        boundary = arguments.get("boundary")
        if boundary is None:
            resolved = [context.resolve(reference) for reference in arguments["boundary_refs"]]
            if len(resolved) == 1 and _is_point_loop(resolved[0]):
                boundary = [_reference_point(point) for point in resolved[0]]
            else:
                boundary = [_reference_point(reference) for reference in resolved]
        return patch_surface(
            boundary,
            continuity=arguments.get("continuity", "position"),
            tolerance=float(arguments.get("tolerance_mm", 1e-6)),
        )

    def _tool_26(self, arguments: dict[str, Any], context: ExecutionContext) -> Any:
        surfaces = [_surface(context.resolve(reference)) for reference in arguments["surface_node_ids"]]
        return stitch_surfaces(surfaces, tolerance=float(arguments["tolerance_mm"]))

    def _tool_27(self, arguments: dict[str, Any], _context: ExecutionContext) -> JointDefinition:
        return _joint(arguments, as_built=False)

    def _tool_28(self, arguments: dict[str, Any], _context: ExecutionContext) -> JointDefinition:
        if arguments.get("preserve_current_placement") is not True:
            raise ValueError("as-built joint requires preserve_current_placement=true")
        return _joint(arguments, as_built=True)

    def _tool_29(self, arguments: dict[str, Any], context: ExecutionContext) -> Any:
        assembly_value = arguments.get("assembly", "assembly")
        assembly = context.resolve(assembly_value) if isinstance(assembly_value, str) else assembly_value
        if not isinstance(assembly, AssemblyKinematics):
            raise TypeError("drive_joints requires an AssemblyKinematics binding")
        joint_value = context.resolve(arguments["joint_node_id"]) if arguments["joint_node_id"] in context.objects else arguments["joint_node_id"]
        joint_id = joint_value.id if isinstance(joint_value, JointDefinition) else str(joint_value)
        return assembly.drive_joint(
            joint_id,
            float(arguments["start"]),
            float(arguments["stop"]),
            steps=int(arguments.get("samples", 25)),
            duration_s=float(arguments.get("duration_s", 1.0)),
        )

    def _tool_30(self, arguments: dict[str, Any], context: ExecutionContext) -> Any:
        contact_set = ContactSet(
            id=str(arguments.get("id", "contact-set")),
            pairs=tuple(tuple(pair) for pair in arguments["component_pairs"]),
            groups=tuple(tuple(group) for group in arguments.get("groups", ())),
            between_groups=tuple((tuple(left), tuple(right)) for left, right in arguments.get("between_groups", ())),
            exclusions=tuple(tuple(pair) for pair in arguments.get("excluded_pairs", ())),
        )
        if "drive" not in arguments:
            return contact_set
        drive = context.resolve(arguments["drive"]) if isinstance(arguments["drive"], str) else arguments["drive"]
        shapes = tuple(_collision_shape(context.resolve(item)) for item in arguments.get("shapes", ()))
        return first_contact_during_drive(drive.samples if hasattr(drive, "samples") else drive, shapes, contact_set)

    def _tool_31(self, arguments: dict[str, Any], context: ExecutionContext) -> Any:
        references = [context.resolve(reference) if isinstance(reference, str) and reference in context.objects else reference for reference in arguments["references"]]
        if arguments.get("density_kg_m3") is not None and references:
            body = references[0]
            if isinstance(body, Body) and body.density_kg_m3 is None:
                body = replace(body, density_kg_m3=arguments["density_kg_m3"])
                references[0] = body
        return measure(arguments["measurement"], references[0], references[1] if len(references) > 1 else None)

    def _tool_32(self, arguments: dict[str, Any], context: ExecutionContext) -> Any:
        bodies = [context.resolve(reference) for reference in arguments["body_refs"]]
        plane = context.resolve(arguments["plane_ref"])
        return section_analysis(bodies, plane, tolerance=float(arguments.get("tolerance_mm", 1e-7)))

    def _tool_33(self, arguments: dict[str, Any], context: ExecutionContext) -> Any:
        bodies = [context.resolve(reference) for reference in arguments["component_refs"]]
        return interference(
            bodies,
            excluded_pairs=arguments.get("excluded_pairs", ()),
            tolerance=float(arguments.get("tolerance_mm", 1e-8)),
        )

    def _tool_34(self, arguments: dict[str, Any], context: ExecutionContext) -> Any:
        method = arguments["method"]
        references = [context.resolve(reference) for reference in arguments.get("references", ())]
        return construct_plane(method, **_construction_arguments(method, references, arguments))

    def _tool_35(self, arguments: dict[str, Any], context: ExecutionContext) -> Any:
        method = arguments["method"]
        references = [context.resolve(reference) for reference in arguments.get("references", ())]
        return construct_axis(method, **_construction_arguments(method, references, arguments))

    def _tool_36(self, arguments: dict[str, Any], context: ExecutionContext) -> Any:
        method = arguments["method"]
        references = [context.resolve(reference) for reference in arguments.get("references", ())]
        values = _construction_arguments(method, references, arguments)
        if arguments.get("coordinates_mm") is not None:
            values["coordinates"] = arguments["coordinates_mm"]
        return construct_point(method, **values)


def get_provider() -> AdvancedCadProvider:
    return AdvancedCadProvider()


def _validate_descriptor_arguments(
    descriptor: ToolDescriptor, arguments: Mapping[str, Any]
) -> None:
    properties = set(descriptor.input_schema.get("properties", {}))
    required = set(descriptor.input_schema.get("required", ()))
    unknown = set(arguments) - properties
    missing = required - set(arguments)
    if unknown:
        raise ValueError(
            f"tool {descriptor.tool_id} received undeclared arguments {sorted(unknown)}"
        )
    if missing:
        raise ValueError(
            f"tool {descriptor.tool_id} is missing required arguments {sorted(missing)}"
        )


def _joint(arguments: Mapping[str, Any], *, as_built: bool) -> JointDefinition:
    lower, upper = arguments.get("lower_limit"), arguments.get("upper_limit")
    identifier = arguments.get("id") or _stable_identifier(
        "joint", arguments["component_a"], arguments["component_b"], arguments["joint_type"]
    )
    return JointDefinition(
        id=str(identifier),
        parent_component=str(arguments["component_a"]),
        child_component=str(arguments["component_b"]),
        kind=str(arguments["joint_type"]),
        parent_interface=str(arguments["interface_a"]),
        child_interface=str(arguments["interface_b"]),
        axis=tuple(arguments.get("axis", (0, 0, 1))),
        limits=JointLimits(lower, upper),
        reference_position=float(arguments.get("reference_position", 0.0)),
        initial_position=float(arguments.get("initial_position", 0.0)),
        as_built=as_built,
    )


def _cage_data(value: Any) -> tuple[Sequence[Sequence[float]], Sequence[Sequence[int]]]:
    if not isinstance(value, Mapping):
        raise TypeError("cage must be a mapping with positions/vertices and faces")
    positions = value.get("positions", value.get("vertices"))
    faces = value.get("faces")
    if positions is None or faces is None:
        raise ValueError("cage requires positions or vertices plus indexed faces")
    if isinstance(positions, Mapping):
        identifiers = list(positions)
        index = {identifier: position for position, identifier in enumerate(identifiers)}
        positions = [item.get("position", item) if isinstance(item, Mapping) else getattr(item, "position", item) for item in positions.values()]
        faces = [[index.get(identifier, identifier) for identifier in (face.get("vertices", face) if isinstance(face, Mapping) else getattr(face, "vertices", face))] for face in (faces.values() if isinstance(faces, Mapping) else faces)]
    return positions, faces


def _selection_kind(identifiers: Sequence[str]) -> str:
    prefixes = {identifier.split(":")[-1][:1] for identifier in identifiers}
    if prefixes == {"e"}:
        return "edge"
    if prefixes == {"f"}:
        return "face"
    return "vertex"


def _surface(value: Any) -> Surface | Mesh:
    if isinstance(value, (Surface, Mesh)):
        return value
    for name in ("surface", "mesh"):
        candidate = getattr(value, name, None)
        if isinstance(candidate, Surface):
            return candidate
        if isinstance(candidate, Mesh):
            return candidate
        if hasattr(candidate, "mesh"):
            return candidate.mesh
    raise TypeError("reference does not resolve to a Surface or Mesh")


def _reference_point(value: Any) -> Any:
    if hasattr(value, "position"):
        return value.position
    if isinstance(value, Mapping):
        return value.get("position", value.get("coordinates", value))
    return value


def _is_point_loop(value: Any) -> bool:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) < 3:
        return False
    return all(
        hasattr(point, "position")
        or (
            isinstance(point, Sequence)
            and not isinstance(point, (str, bytes))
            and len(point) == 3
        )
        for point in value
    )


def _construction_arguments(method: str, references: Sequence[Any], source: Mapping[str, Any]) -> dict[str, Any]:
    values = {name: source[name] for name in ("id", "origin", "normal", "x_axis", "direction", "position", "point", "tolerance") if name in source}
    if method == "offset":
        values.update(plane=references[0], offset=source["offset_mm"])
    elif method == "angled":
        values.update(plane=references[0], axis=references[1], angle_degrees=source["angle_deg"])
    elif method == "three_point":
        values.update(first=references[0], second=references[1], third=references[2])
    elif method == "tangent":
        values.update(reference=references[0], point=source.get("point", references[1]))
    elif method == "midplane":
        values.update(first=references[0], second=references[1])
    elif method in {"two_points", "intersection"}:
        values.update(first=references[0], second=references[1])
    elif method in {"cylinder", "cone", "center"}:
        values.update(reference=references[0])
    elif method == "projection":
        values.update(point=references[0], target=references[1])
    return values


def _collision_shape(value: Any) -> CollisionShape:
    if isinstance(value, CollisionShape):
        return value
    if not isinstance(value, Mapping):
        raise TypeError("collision shape must be typed or a mapping")
    shape_data = value["shape"]
    if "radius" in shape_data:
        primitive = Sphere(tuple(shape_data.get("center", (0, 0, 0))), float(shape_data["radius"]))
    else:
        primitive = AABB(tuple(shape_data["minimum"]), tuple(shape_data["maximum"]))
    return CollisionShape(str(value["component_id"]), primitive, id=value.get("id"))


def _result_evidence(result: Any) -> Mapping[str, Any]:
    evidence: dict[str, Any] = {"result_type": type(result).__name__}
    for name in ("proof", "topology", "conversion", "method", "capability_tier", "status"):
        if hasattr(result, name):
            evidence[name] = jsonable(getattr(result, name))
    return evidence


def _result_diagnostics(result: Any) -> tuple[str, ...]:
    diagnostics = getattr(result, "diagnostics", ())
    return tuple(getattr(item, "message", str(item)) for item in diagnostics)


def _stable_identifier(prefix: str, *parts: Any) -> str:
    digest = hashlib.sha256("\0".join(str(part) for part in parts).encode()).hexdigest()[:12]
    return f"{prefix}-{digest}"
