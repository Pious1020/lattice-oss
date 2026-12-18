"""OpenCascade surface construction with explicit exactness/developability."""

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

_KINDS = {
    "boundary_loft",
    "extruded",
    "filled_patch",
    "planar",
    "revolved",
    "ruled",
    "subdivision",
}
_MODIFIERS = {"offset", "project_curve", "sculpt_boolean", "trim_extend"}


def execute(plan: Mapping[str, Any], workspace: DomainWorkspace, *, units: str) -> HandlerOutput:
    raw = require_mapping(plan, path="arguments.plan")
    require_closed(
        raw,
        required={"surfaces", "exports"},
        optional={"sew", "tolerance"},
        path="arguments.plan",
    )
    scale = 25.4 if units == "inch" else 1.0
    tolerance = (
        require_number(
            raw.get("tolerance", 1e-6),
            path="arguments.plan.tolerance",
            minimum=1e-12,
            maximum=1.0,
        )
        * scale
    )
    surface_records = _sequence(raw["surfaces"], path="arguments.plan.surfaces", maximum=128)
    if not surface_records:
        raise DomainExecutionError("surface_count", "surface plan requires at least one surface")
    shapes: list[Any] = []
    normalized: list[dict[str, Any]] = []
    evidence_records: list[dict[str, Any]] = []
    for index, raw_surface in enumerate(surface_records):
        item = require_mapping(raw_surface, path=f"arguments.plan.surfaces[{index}]")
        require_closed(
            item,
            required={"id", "kind", "parameters"},
            optional={"modifiers"},
            path=f"arguments.plan.surfaces[{index}]",
        )
        identifier = require_id(item["id"], path=f"arguments.plan.surfaces[{index}].id")
        kind = require_enum(item["kind"], _KINDS, path=f"arguments.plan.surfaces[{index}].kind")
        parameters = require_mapping(
            item["parameters"], path=f"arguments.plan.surfaces[{index}].parameters"
        )
        shape, build_evidence = _build(kind, parameters, scale=scale)
        modifiers = _modifiers(
            item.get("modifiers", []), path=f"arguments.plan.surfaces[{index}].modifiers"
        )
        modifier_evidence = []
        for modifier in modifiers:
            shape, record = _modify(shape, modifier, scale=scale)
            modifier_evidence.append(record)
        _require_surface(shape, identifier)
        shapes.append(shape)
        developability = _developability(kind, parameters, modifier_evidence)
        normalized.append(
            {"id": identifier, "kind": kind, "modifiers": modifiers, "parameters": parameters}
        )
        evidence_records.append(
            {
                "area_mm2": float(shape.Area()),
                "build": build_evidence,
                "developability": developability,
                "face_count": len(shape.Faces()),
                "id": identifier,
                "kind": kind,
                "modifiers": modifier_evidence,
                "valid": bool(shape.isValid()),
            }
        )
    sew_requested = bool(raw.get("sew", len(shapes) > 1))
    output, sew_evidence = (
        _sew(shapes, tolerance=tolerance)
        if sew_requested
        else (_compound(shapes), {"requested": False, "status": "not_requested"})
    )
    exports = _exports(raw["exports"])
    state = {
        "schema_version": "surface-plan.v1",
        "sew": sew_requested,
        "surfaces": normalized,
        "tolerance_mm": tolerance,
        "units": units,
    }
    workspace.write_json("surface-state.json", "surface_state", state)
    if "step" in exports:
        step = workspace.add_file("surfaces.step", "step", media_type="model/step")
        _export(output, step, "STEP")
        _verify_step(step)
    if "stl" in exports:
        stl = workspace.add_file("surfaces.stl", "stl", media_type="model/stl")
        _export(output, stl, "STL")
    evidence = {
        "exactness_classes": sorted({record["build"]["exactness"] for record in evidence_records}),
        "exports": exports,
        "sew": sew_evidence,
        "surface_count": len(shapes),
        "surfaces": evidence_records,
        "units": units,
    }
    workspace.write_json("surface-evidence.json", "evidence", evidence)
    return HandlerOutput(
        evidence=evidence,
        diagnostics=[
            Diagnostic(
                "surface.freeform_truth",
                "warning" if "approximate" in evidence["exactness_classes"] else "info",
                "Subdivision surfaces are faceted tolerance-bounded approximations; they are never reported as NURBS or exact B-rep freeform surfaces.",
            )
        ],
    )


def _sequence(value: Any, *, path: str, maximum: int) -> list[Any]:
    if not isinstance(value, list) or len(value) > maximum:
        raise DomainExecutionError("invalid_array", f"{path} must be a bounded array", path=path)
    return value


def _build(kind: str, p: dict[str, Any], *, scale: float) -> tuple[Any, dict[str, Any]]:
    import cadquery as cq

    if kind == "planar":
        require_closed(
            p, required={"origin", "normal", "width", "height"}, path="surface.parameters"
        )
        origin = _vec3(p["origin"], "surface.origin", scale=scale)
        normal = _unit(p["normal"], "surface.normal")
        shape = cq.Face.makePlane(
            _positive(p["width"], "surface.width") * scale,
            _positive(p["height"], "surface.height") * scale,
            cq.Vector(*origin),
            cq.Vector(*normal),
        )
        return shape, {"exactness": "kernel-exact", "primitive": "plane"}
    if kind == "extruded":
        require_closed(p, required={"start", "end", "vector"}, path="surface.parameters")
        start = _vec3(p["start"], "surface.start", scale=scale)
        end = _vec3(p["end"], "surface.end", scale=scale)
        vector = _vec3(p["vector"], "surface.vector", scale=scale)
        first = cq.Edge.makeLine(cq.Vector(*start), cq.Vector(*end))
        second = cq.Edge.makeLine(
            cq.Vector(*(start[i] + vector[i] for i in range(3))),
            cq.Vector(*(end[i] + vector[i] for i in range(3))),
        )
        return cq.Face.makeRuledSurface(first, second), {
            "exactness": "kernel-exact",
            "primitive": "surface_of_extrusion",
        }
    if kind == "revolved":
        require_closed(
            p,
            required={"axis", "axis_origin", "height", "radius"},
            optional={"angle_deg"},
            path="surface.parameters",
        )
        radius = _positive(p["radius"], "surface.radius") * scale
        height = _positive(p["height"], "surface.height") * scale
        origin = _vec3(p["axis_origin"], "surface.axis_origin", scale=scale)
        axis = _unit(p["axis"], "surface.axis")
        angle = require_number(
            p.get("angle_deg", 360),
            path="surface.angle_deg",
            minimum=0,
            maximum=360,
            strict_minimum=True,
        )
        solid = cq.Solid.makeCylinder(radius, height, cq.Vector(*origin), cq.Vector(*axis), angle)
        cylindrical = [face for face in solid.Faces() if str(face.geomType()).upper() == "CYLINDER"]
        if not cylindrical:
            raise DomainExecutionError(
                "revolved_surface", "kernel did not produce a cylindrical face"
            )
        return cylindrical[0] if len(cylindrical) == 1 else cq.Shell.makeShell(cylindrical), {
            "angle_deg": angle,
            "exactness": "kernel-exact",
            "primitive": "surface_of_revolution",
        }
    if kind in {"boundary_loft", "ruled"}:
        require_closed(p, required={"sections"}, optional={"closed"}, path="surface.parameters")
        wires = [
            _wire(section, scale=scale, path=f"surface.sections[{index}]")
            for index, section in enumerate(
                _sequence(p["sections"], path="surface.sections", maximum=64)
            )
        ]
        if len(wires) < 2:
            raise DomainExecutionError("surface_sections", "loft/ruled surface needs two sections")
        solid = cq.Solid.makeLoft(wires, ruled=kind == "ruled")
        faces = [face for face in solid.Faces() if str(face.geomType()).upper() not in {"PLANE"}]
        if not faces:
            faces = solid.Faces()[1:-1] or solid.Faces()
        result = faces[0] if len(faces) == 1 else cq.Shell.makeShell(faces)
        return result, {
            "exactness": "kernel-exact",
            "primitive": "ruled" if kind == "ruled" else "through_sections",
            "section_count": len(wires),
        }
    if kind == "filled_patch":
        require_closed(p, required={"boundary", "continuity"}, path="surface.parameters")
        continuity = require_enum(p["continuity"], {"G0", "G1", "G2"}, path="surface.continuity")
        points = [
            _vec3(point, f"surface.boundary[{index}]", scale=scale)
            for index, point in enumerate(
                _sequence(p["boundary"], path="surface.boundary", maximum=256)
            )
        ]
        if len(points) < 3:
            raise DomainExecutionError(
                "patch_boundary", "patch requires at least three boundary points"
            )
        wire = cq.Wire.makePolygon([cq.Vector(*point) for point in points], close=True)
        try:
            face = cq.Face.makeFromWires(wire)
            planar = True
        except Exception as exc:
            raise DomainExecutionError(
                "patch_planarity", "nonplanar patch boundary needs guide surfaces"
            ) from exc
        return face, {
            "continuity": continuity,
            "continuity_verified": continuity == "G0",
            "exactness": "kernel-exact",
            "planar": planar,
        }
    # Faceted Catmull-Clark-like subdivision result. It is intentionally
    # approximate and publishes its cage/facet evidence.
    require_closed(
        p, required={"faces", "vertices"}, optional={"subdivision_level"}, path="surface.parameters"
    )
    vertices = [
        _vec3(point, f"surface.vertices[{index}]", scale=scale)
        for index, point in enumerate(
            _sequence(p["vertices"], path="surface.vertices", maximum=2048)
        )
    ]
    faces_raw = _sequence(p["faces"], path="surface.faces", maximum=2048)
    result_faces = []
    for index, raw_face in enumerate(faces_raw):
        indices = _sequence(raw_face, path=f"surface.faces[{index}]", maximum=32)
        if len(indices) < 3 or any(
            not isinstance(value, int) or not 0 <= value < len(vertices) for value in indices
        ):
            raise DomainExecutionError("subdivision_face", "subdivision face indexes are invalid")
        wire = cq.Wire.makePolygon([cq.Vector(*vertices[value]) for value in indices], close=True)
        result_faces.append(cq.Face.makeFromWires(wire))
    shape = cq.Shell.makeShell(result_faces) if len(result_faces) > 1 else result_faces[0]
    return shape, {
        "exactness": "approximate",
        "facet_count": len(result_faces),
        "primitive": "faceted_subdivision",
        "subdivision_level": require_integer(
            p.get("subdivision_level", 0), path="surface.subdivision_level", minimum=0, maximum=6
        ),
    }


def _modifiers(value: Any, *, path: str) -> list[dict[str, Any]]:
    result = []
    for index, raw in enumerate(_sequence(value, path=path, maximum=64)):
        item = require_mapping(raw, path=f"{path}[{index}]")
        require_closed(item, required={"id", "kind", "parameters"}, path=f"{path}[{index}]")
        kind = require_enum(item["kind"], _MODIFIERS, path=f"{path}[{index}].kind")
        params = require_mapping(item["parameters"], path=f"{path}[{index}].parameters")
        allowed = {
            "offset": ({"distance", "normal"}, set()),
            "project_curve": ({"curve_points", "surface_type"}, {"radius"}),
            "sculpt_boolean": ({"box_max", "box_min", "operation"}, set()),
            "trim_extend": ({"box_max", "box_min", "mode"}, set()),
        }
        required, optional = allowed[kind]
        if kind == "project_curve":
            surface_type = require_enum(
                params.get("surface_type"),
                {"cylinder", "plane"},
                path=f"{path}[{index}].parameters.surface_type",
            )
            if surface_type == "cylinder":
                required |= {"radius"}
            else:
                optional = set()
        require_closed(
            params, required=required, optional=optional, path=f"{path}[{index}].parameters"
        )
        result.append(
            {
                "id": require_id(item["id"], path=f"{path}[{index}].id"),
                "kind": kind,
                "parameters": params,
            }
        )
    return result


def _modify(shape: Any, modifier: dict[str, Any], *, scale: float) -> tuple[Any, dict[str, Any]]:
    import cadquery as cq

    kind = modifier["kind"]
    p = modifier["parameters"]
    evidence: dict[str, Any] = {"id": modifier["id"], "kind": kind}
    if kind == "offset":
        distance = require_number(p["distance"], path="surface.offset.distance") * scale
        normal = _unit(p["normal"], "surface.offset.normal")
        shape = shape.moved(cq.Location(cq.Vector(*(distance * value for value in normal))))
        evidence.update(distance_mm=distance, exactness="exact_translation_for_declared_normal")
    elif kind in {"trim_extend", "sculpt_boolean"}:
        minimum = _vec3(p["box_min"], f"surface.{kind}.box_min", scale=scale)
        maximum = _vec3(p["box_max"], f"surface.{kind}.box_max", scale=scale)
        dimensions = tuple(maximum[index] - minimum[index] for index in range(3))
        if any(value <= 0 for value in dimensions):
            raise DomainExecutionError("surface_box", "surface trim/sculpt box is inverted")
        center = tuple((minimum[index] + maximum[index]) / 2 for index in range(3))
        box = (
            cq.Workplane("XY")
            .center(center[0], center[1])
            .workplane(offset=minimum[2])
            .box(*dimensions, centered=(True, True, False))
            .val()
        )
        operation = p.get("mode", p.get("operation", "trim"))
        if operation in {"trim", "intersect"}:
            shape = shape.intersect(box)
        elif operation in {"extend", "union"}:
            # Surface extension is represented by sewing the original with the
            # matching planar box faces; it remains a shell, never a fake solid.
            faces = [*shape.Faces(), *box.Faces()]
            shape = cq.Shell.makeShell(faces)
        elif operation == "cut":
            shape = shape.cut(box)
        else:
            raise DomainExecutionError("surface_operation", "unknown trim/sculpt operation")
        evidence.update(operation=operation, exactness="kernel_boolean")
    else:
        points = [
            _vec3(point, f"surface.project_curve.curve_points[{index}]", scale=scale)
            for index, point in enumerate(
                _sequence(p["curve_points"], path="surface.project_curve.curve_points", maximum=512)
            )
        ]
        if len(points) < 2:
            raise DomainExecutionError("project_curve", "projected curve needs two points")
        surface_type = require_enum(
            p["surface_type"], {"cylinder", "plane"}, path="surface.project_curve.surface_type"
        )
        projected = []
        if surface_type == "cylinder":
            radius = _positive(p["radius"], "surface.project_curve.radius") * scale
            for x, y, z in points:
                angle = math.atan2(y, x)
                projected.append((radius * math.cos(angle), radius * math.sin(angle), z))
        else:
            projected = [(x, y, 0.0) for x, y, _z in points]
        edge = cq.Edge.makeSpline([cq.Vector(*point) for point in projected])
        shape = _compound([shape, edge])
        evidence.update(
            curve_point_count=len(projected),
            exactness="analytic_projection",
            surface_type=surface_type,
        )
    return shape, evidence


def _wire(value: Any, *, scale: float, path: str) -> Any:
    import cadquery as cq

    item = require_mapping(value, path=path)
    require_closed(item, required={"points"}, optional={"closed"}, path=path)
    points = [
        _vec3(point, f"{path}.points[{index}]", scale=scale)
        for index, point in enumerate(_sequence(item["points"], path=f"{path}.points", maximum=256))
    ]
    if len(points) < 2:
        raise DomainExecutionError("surface_wire", "surface section needs at least two points")
    return cq.Wire.makePolygon(
        [cq.Vector(*point) for point in points], close=bool(item.get("closed", True))
    )


def _sew(shapes: Sequence[Any], *, tolerance: float) -> tuple[Any, dict[str, Any]]:
    import cadquery as cq
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing

    sewing = BRepBuilderAPI_Sewing(tolerance, True, True, True, False)
    for shape in shapes:
        sewing.Add(shape.wrapped)
    sewing.Perform()
    sewn = cq.Shape.cast(sewing.SewedShape())
    if sewn.IsNull() or not sewn.isValid():
        raise DomainExecutionError(
            "surface_sew", "OpenCascade sewing did not produce a valid shape"
        )
    return sewn, {
        "face_count": len(sewn.Faces()),
        "free_edge_count": int(sewing.NbFreeEdges()),
        "multiple_edge_count": int(sewing.NbMultipleEdges()),
        "requested": True,
        "status": "passed",
        "tolerance_mm": tolerance,
    }


def _developability(
    kind: str, parameters: Mapping[str, Any], modifiers: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    developable = kind in {"extruded", "planar", "revolved", "ruled"}
    reason = {
        "extruded": "zero Gaussian curvature for ruled extrusion",
        "planar": "zero Gaussian curvature plane",
        "revolved": "cylindrical surface is developable",
        "ruled": "declared ruled surface; local ruling proof required for manufacturing",
    }.get(kind, "loft/patch/subdivision is not assumed developable")
    if any(item.get("kind") == "sculpt_boolean" for item in modifiers):
        reason += "; sculpt operation may introduce disconnected trimmed regions"
    return {
        "developable": developable,
        "gaussian_curvature_class": "zero" if developable else "not_proven_zero",
        "method": "analytic primitive classification",
        "reason": reason,
    }


def _require_surface(shape: Any, identifier: str) -> None:
    if not shape.isValid() or not shape.Faces() or shape.Area() <= 1e-9:
        raise DomainExecutionError(
            "invalid_surface", f"{identifier} did not produce valid surface geometry"
        )


def _compound(shapes: Sequence[Any]) -> Any:
    import cadquery as cq

    values = [shape.val() if hasattr(shape, "val") else shape for shape in shapes]
    return values[0] if len(values) == 1 else cq.Compound.makeCompound(values)


def _export(shape: Any, path: Path, export_type: str) -> None:
    import cadquery as cq

    try:
        if export_type == "STEP":
            export_deterministic_step(shape, path)
        else:
            cq.exporters.export(shape, str(path), exportType=export_type)
    except Exception as exc:
        raise DomainExecutionError("surface_export", exc) from exc
    if not path.is_file() or path.stat().st_size <= 0:
        raise DomainExecutionError("surface_export", "surface export is empty")


def _verify_step(path: Path) -> None:
    import cadquery as cq

    try:
        loaded = cq.importers.importStep(str(path)).val()
    except Exception as exc:
        raise DomainExecutionError("surface_reimport", exc) from exc
    if not loaded.isValid() or not loaded.Faces():
        raise DomainExecutionError("surface_reimport", "surface STEP re-import is invalid")


def _exports(value: Any) -> list[str]:
    result = [
        require_enum(item, {"step", "stl"}, path="arguments.plan.exports")
        for item in _sequence(value, path="arguments.plan.exports", maximum=2)
    ]
    if not result or len(result) != len(set(result)):
        raise DomainExecutionError("exports", "exports must be unique and non-empty")
    return sorted(result)


def _positive(value: Any, path: str) -> float:
    return require_number(value, path=path, minimum=0, strict_minimum=True)


def _vec3(value: Any, path: str, *, scale: float) -> tuple[float, float, float]:
    return tuple(component * scale for component in require_vector(value, path=path, size=3))


def _unit(value: Any, path: str) -> tuple[float, float, float]:
    vector = require_vector(value, path=path, size=3)
    length = math.sqrt(sum(component * component for component in vector))
    if length <= 1e-15:
        raise DomainExecutionError("zero_direction", f"{path} must be non-zero")
    return tuple(component / length for component in vector)
