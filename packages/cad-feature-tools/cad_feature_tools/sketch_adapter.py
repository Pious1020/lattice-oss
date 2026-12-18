"""Provider adapter for stable-ID sketch geometry and solver evidence."""

from __future__ import annotations

import copy
import math
from collections.abc import Mapping, Sequence
from typing import Any

from cad_ir import ParametricDocument, UnitValue
from cad_ir.constraints import solve_sketch
from cad_ir.sketch import (
    ArcEntity,
    CircleEntity,
    Constraint,
    Dimension,
    GeometryOperationResult,
    LineEntity,
    PointReference,
    Sketch,
    SplineEntity,
    arc_by_center_endpoints,
    arc_by_three_points,
    arc_tangent,
    circle_by_diameter,
    circle_by_radius,
    create_line,
    create_spline,
    extend_entity,
    mirror_entities,
    offset_entities,
    rectangle_by_center,
    rectangle_by_corners,
    trim_entity,
    validate_sketch,
)

_DEFAULT_WORKPLANE = {
    "id": "frame-xy",
    "origin": [0.0, 0.0, 0.0],
    "x_axis": [1.0, 0.0, 0.0],
    "y_axis": [0.0, 1.0, 0.0],
    "normal": [0.0, 0.0, 1.0],
}


def execute_sketch_call(request: Mapping[str, Any]) -> dict[str, Any]:
    arguments = dict(request["arguments"])
    document, sketch, workplane = _load_document(request, arguments)
    feature_id = arguments.get("feature_id", f"entity-{request['call_id']}")
    tool_id = request["tool_id"]
    mapping: dict[str, Any]

    if tool_id == "sketch.line":
        entity = create_line(
            feature_id,
            arguments["start"],
            arguments["end"],
            construction=arguments.get("construction", False),
        )
        sketch = _append_entities(sketch, (entity,))
        mapping = _creation_mapping(feature_id, (entity.id,))
    elif tool_id == "sketch.rectangle":
        if arguments["mode"] == "center":
            result = rectangle_by_center(
                feature_id,
                arguments["center"],
                arguments["width"],
                arguments["height"],
                construction=arguments.get("construction", False),
            )
        else:
            result = rectangle_by_corners(
                feature_id,
                arguments["corner_a"],
                arguments["corner_b"],
                construction=arguments.get("construction", False),
            )
        sketch = _append_entities(sketch, result.entities)
        mapping = result.mapping.model_dump(mode="json")
    elif tool_id == "sketch.circle":
        if "radius" in arguments:
            entity = circle_by_radius(
                feature_id,
                arguments["center"],
                arguments["radius"],
                construction=arguments.get("construction", False),
            )
        else:
            entity = circle_by_diameter(
                feature_id,
                arguments["center"],
                arguments["diameter"],
                construction=arguments.get("construction", False),
            )
        sketch = _append_entities(sketch, (entity,))
        mapping = _creation_mapping(feature_id, (entity.id,))
    elif tool_id == "sketch.arc":
        mode = arguments["mode"]
        if mode == "three_points":
            entity = arc_by_three_points(
                feature_id,
                arguments["start"],
                arguments["middle"],
                arguments["end"],
                construction=arguments.get("construction", False),
            )
        elif mode == "tangent":
            entity = arc_tangent(
                feature_id,
                arguments["start"],
                arguments["end"],
                arguments["tangent"],
                construction=arguments.get("construction", False),
            )
        else:
            entity = arc_by_center_endpoints(
                feature_id,
                arguments["center"],
                arguments["start"],
                arguments["end"],
                clockwise=arguments.get("clockwise", False),
                major=arguments.get("major", False),
                construction=arguments.get("construction", False),
            )
        sketch = _append_entities(sketch, (entity,))
        mapping = _creation_mapping(feature_id, (entity.id,))
    elif tool_id == "sketch.spline":
        points = arguments["points"]
        mode = arguments["mode"]
        degree = arguments.get("degree", min(3, len(points) - 1))
        entity = create_spline(
            feature_id,
            interpolation_points=points if mode == "interpolation" else (),
            control_points=points if mode == "control" else (),
            degree=degree,
            continuity=arguments.get("continuity", "C2"),
            closed=arguments.get("closed", False),
            construction=arguments.get("construction", False),
        )
        sketch = _append_entities(sketch, (entity,))
        mapping = _creation_mapping(feature_id, (entity.id,))
    elif tool_id == "sketch.offset":
        result, mapping = _offset(sketch, feature_id, arguments)
        sketch = _replace_entities(sketch, result.entities)
    elif tool_id == "sketch.mirror":
        result = mirror_entities(
            sketch,
            arguments["entity_ids"],
            arguments["axis_start"],
            arguments["axis_end"],
            feature_id,
        )
        sketch = _replace_entities(sketch, result.entities)
        mapping = result.mapping.model_dump(mode="json")
    elif tool_id == "sketch.trim":
        result = trim_entity(
            sketch,
            arguments["entity_id"],
            arguments["cutter_entity_ids"],
            arguments["trim_point"],
            feature_id,
        )
        sketch = _replace_entities(sketch, result.entities)
        mapping = result.mapping.model_dump(mode="json")
    elif tool_id == "sketch.extend":
        result = extend_entity(
            sketch,
            arguments["entity_id"],
            arguments["target_entity_ids"],
            arguments["endpoint"],
            feature_id,
        )
        sketch = _replace_entities(sketch, result.entities)
        mapping = result.mapping.model_dump(mode="json")
    elif tool_id == "sketch.dimension":
        dimension = _dimension(feature_id, arguments)
        sketch = _append_dimension(sketch, dimension)
        mapping = _record_mapping(feature_id, dimension.entity_ids, dimension.references)
    elif tool_id == "sketch.constraint":
        constraint = _constraint(feature_id, arguments)
        sketch = _append_constraint(sketch, constraint)
        mapping = _record_mapping(feature_id, constraint.entity_ids, constraint.references)
    else:  # pragma: no cover - provider registration prevents this path
        raise ValueError(f"unsupported sketch tool {tool_id!r}")

    solved = solve_sketch(sketch)
    profile = validate_sketch(solved.sketch)
    updated_document = _updated_document(
        document,
        request=request,
        sketch=solved.sketch,
        workplane=workplane,
        mapping=mapping,
    )
    warnings = [diagnostic.message for diagnostic in profile.diagnostics]
    if solved.status == "under_constrained":
        warnings.append(
            f"sketch is under-constrained with {solved.degrees_of_freedom} degrees of freedom"
        )
    failed = solved.status in {"over_constrained", "invalid"} or profile.state == "invalid"
    return {
        "status": "failure" if failed else "success",
        "artifacts": {
            "canonical_ir": updated_document,
            "preview_scene": _preview_scene(solved.sketch, workplane),
        },
        "measurements": {
            "constraint_count": len(solved.sketch.constraints),
            "degrees_of_freedom": solved.degrees_of_freedom,
            "dimension_count": len(solved.sketch.dimensions),
            "entity_count": len(solved.sketch.entities),
            "reference_bounds_2d_mm": _reference_bounds(solved.sketch),
        },
        "evidence": {
            "conflicting_constraint_ids": list(solved.conflicting_record_ids),
            "entity_mapping": mapping,
            "independent_validation": {
                "passed": solved.independently_validated,
                "diagnostics": [
                    diagnostic.model_dump(mode="json")
                    for diagnostic in solved.diagnostics
                ],
            },
            "profile_state": profile.model_dump(mode="json"),
            "solver_status": solved.status,
        },
        "warnings": warnings,
        "provenance": {
            "body_id": solved.sketch.body_id,
            "document_id": updated_document["document_id"],
            "feature_id": feature_id,
            "frame_id": solved.sketch.frame_id,
            "generation": request["generation"],
            "kernel": "cad_ir.sketch",
            "sketch_id": solved.sketch.id,
        },
        "diagnostics": [
            diagnostic.model_dump(mode="json") for diagnostic in solved.diagnostics
        ],
    }


def _load_document(
    request: Mapping[str, Any],
    arguments: Mapping[str, Any],
) -> tuple[dict[str, Any], Sketch, dict[str, Any]]:
    raw = arguments.get("document")
    if raw is None:
        document_id = arguments.get("document_id", f"document-{request['generation']}")
        sketch_id = arguments.get("sketch_id", f"sketch-{request['generation']}")
        body_id = arguments.get("body_id", f"body-{request['generation']}")
        workplane = copy.deepcopy(arguments.get("workplane", _DEFAULT_WORKPLANE))
        _validate_workplane(workplane)
        sketch = Sketch(
            id=sketch_id,
            frame_id=workplane["id"],
            body_id=body_id,
        )
        return (
            {
                "artifact_schema": "lattice.sketch_execution.v1",
                "document_id": document_id,
                "generation": request["generation"],
                "workplane": workplane,
            },
            sketch,
            workplane,
        )
    if not isinstance(raw, Mapping):
        raise TypeError("document must be a mapping")
    document = copy.deepcopy(dict(raw))
    raw_sketch = document.get("sketch")
    if not isinstance(raw_sketch, Mapping):
        raw_sketch = _selected_collection_record(
            document,
            "sketches",
            arguments.get("sketch_id"),
        )
    if not isinstance(raw_sketch, Mapping):
        raise ValueError("document must contain a serialized sketch or sketches collection")
    sketch = Sketch.model_validate(raw_sketch)
    raw_workplane = document.get("workplane")
    if isinstance(raw_workplane, Mapping):
        workplane = copy.deepcopy(dict(raw_workplane))
    else:
        raw_frame = _selected_collection_record(
            document,
            "frames",
            sketch.frame_id,
        )
        workplane = (
            _workplane_from_frame(raw_frame)
            if isinstance(raw_frame, Mapping)
            else copy.deepcopy(_DEFAULT_WORKPLANE)
        )
    _validate_workplane(workplane)
    if workplane["id"] != sketch.frame_id:
        raise ValueError("document workplane ID does not match sketch frame_id")
    document.setdefault("artifact_schema", "lattice.sketch_execution.v1")
    document.setdefault(
        "document_id",
        document.get(
            "id",
            arguments.get("document_id", f"document-{request['generation']}"),
        ),
    )
    return document, sketch, workplane


def _collection_records(document: Mapping[str, Any], key: str) -> list[dict[str, Any]]:
    raw = document.get(key, ())
    if isinstance(raw, Mapping):
        records = []
        for identifier, value in raw.items():
            if not isinstance(value, Mapping):
                raise ValueError(f"document {key} collection values must be objects")
            record = copy.deepcopy(dict(value))
            record.setdefault("id", identifier)
            records.append(record)
        return records
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        if not all(isinstance(value, Mapping) for value in raw):
            raise ValueError(f"document {key} collection values must be objects")
        return [copy.deepcopy(dict(value)) for value in raw]
    raise ValueError(f"document {key} must be an array or ID-keyed object")


def _selected_collection_record(
    document: Mapping[str, Any],
    key: str,
    identifier: object,
) -> dict[str, Any] | None:
    if key not in document:
        return None
    records = _collection_records(document, key)
    if isinstance(identifier, str):
        matching = [record for record in records if record.get("id") == identifier]
        if len(matching) != 1:
            raise ValueError(f"document {key} does not contain unique ID {identifier!r}")
        return matching[0]
    if len(records) != 1:
        raise ValueError(f"document {key} requires an explicit stable ID")
    return records[0]


def _workplane_from_frame(frame: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": frame["id"],
        "origin": copy.deepcopy(frame.get("origin_mm", frame.get("origin", [0, 0, 0]))),
        "x_axis": copy.deepcopy(frame.get("x_axis", [1, 0, 0])),
        "y_axis": copy.deepcopy(frame.get("y_axis", [0, 1, 0])),
        "normal": copy.deepcopy(
            frame.get("z_axis", frame.get("normal", [0, 0, 1]))
        ),
    }


def _validate_workplane(workplane: Mapping[str, Any]) -> None:
    required = {"id", "origin", "x_axis", "y_axis", "normal"}
    if set(workplane) != required:
        raise ValueError("workplane must contain id, origin, x_axis, y_axis, and normal")
    x_axis = _unit_vector(workplane["x_axis"], name="x_axis")
    y_axis = _unit_vector(workplane["y_axis"], name="y_axis")
    normal = _unit_vector(workplane["normal"], name="normal")
    if abs(sum(a * b for a, b in zip(x_axis, y_axis, strict=True))) > 1e-7:
        raise ValueError("workplane x_axis and y_axis must be perpendicular")
    cross = (
        x_axis[1] * y_axis[2] - x_axis[2] * y_axis[1],
        x_axis[2] * y_axis[0] - x_axis[0] * y_axis[2],
        x_axis[0] * y_axis[1] - x_axis[1] * y_axis[0],
    )
    if sum(a * b for a, b in zip(cross, normal, strict=True)) < 1.0 - 1e-7:
        raise ValueError("workplane normal must equal x_axis cross y_axis")


def _unit_vector(value: Sequence[float], *, name: str) -> tuple[float, float, float]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) != 3:
        raise ValueError(f"workplane {name} must contain three numbers")
    vector = tuple(float(component) for component in value)
    if not all(math.isfinite(component) for component in vector):
        raise ValueError(f"workplane {name} must contain finite numbers")
    magnitude = math.sqrt(sum(component * component for component in vector))
    if magnitude <= 1e-12:
        raise ValueError(f"workplane {name} must be non-zero")
    return tuple(component / magnitude for component in vector)


def _reset_sketch(sketch: Sketch, **updates: Any) -> Sketch:
    payload = sketch.model_dump(mode="python")
    payload.update(updates)
    payload["solver_status"] = "not_requested"
    payload["degrees_of_freedom"] = None
    return Sketch.model_validate(payload)


def _append_entities(sketch: Sketch, entities: Sequence[Any]) -> Sketch:
    existing = {entity.id for entity in sketch.entities}
    duplicates = sorted(existing & {entity.id for entity in entities})
    if duplicates:
        raise ValueError(f"sketch already contains entity {duplicates[0]!r}")
    return _reset_sketch(sketch, entities=(*sketch.entities, *entities))


def _replace_entities(sketch: Sketch, entities: Sequence[Any]) -> Sketch:
    return _reset_sketch(sketch, entities=tuple(entities))


def _append_dimension(sketch: Sketch, dimension: Dimension) -> Sketch:
    return _reset_sketch(sketch, dimensions=(*sketch.dimensions, dimension))


def _append_constraint(sketch: Sketch, constraint: Constraint) -> Sketch:
    return _reset_sketch(sketch, constraints=(*sketch.constraints, constraint))


def _creation_mapping(operation_id: str, entity_ids: Sequence[str]) -> dict[str, Any]:
    return {
        "operation_id": operation_id,
        "source_to_outputs": {operation_id: list(entity_ids)},
        "output_to_sources": {entity_id: [operation_id] for entity_id in entity_ids},
    }


def _record_mapping(
    operation_id: str,
    entity_ids: Sequence[str],
    references: Sequence[PointReference],
) -> dict[str, Any]:
    sources = sorted({*entity_ids, *(reference.entity_id for reference in references)})
    return {
        "operation_id": operation_id,
        "source_to_outputs": {source: [source] for source in sources},
        "output_to_sources": {source: [source] for source in sources},
    }


def _offset(
    sketch: Sketch,
    operation_id: str,
    arguments: Mapping[str, Any],
) -> tuple[GeometryOperationResult, dict[str, Any]]:
    side = arguments.get("side", "left")
    distance = abs(float(arguments["distance"]))
    entity_ids = arguments["entity_ids"]
    if side != "both":
        signed = distance if side == "left" else -distance
        result = offset_entities(sketch, entity_ids, signed, operation_id)
        return result, result.mapping.model_dump(mode="json")
    left = offset_entities(sketch, entity_ids, distance, f"{operation_id}.left")
    right = offset_entities(sketch, entity_ids, -distance, f"{operation_id}.right")
    left_ids = {
        entity_id
        for outputs in left.mapping.source_to_outputs.values()
        for entity_id in outputs
    }
    right_ids = {
        entity_id
        for outputs in right.mapping.source_to_outputs.values()
        for entity_id in outputs
    }
    retained = [entity for entity in sketch.entities if entity.id not in set(entity_ids)]
    outputs = [entity for entity in left.entities if entity.id in left_ids]
    outputs.extend(entity for entity in right.entities if entity.id in right_ids)
    source_to_outputs = {
        source: [
            *left.mapping.source_to_outputs[source],
            *right.mapping.source_to_outputs[source],
        ]
        for source in sorted(entity_ids)
    }
    output_to_sources = {
        output: [source]
        for source, output_ids in source_to_outputs.items()
        for output in output_ids
    }
    mapping = {
        "operation_id": operation_id,
        "source_to_outputs": source_to_outputs,
        "output_to_sources": output_to_sources,
    }
    return (
        GeometryOperationResult(
            entities=tuple((*retained, *outputs)),
            mapping={
                "operation_id": operation_id,
                "source_to_outputs": {
                    key: tuple(value) for key, value in source_to_outputs.items()
                },
                "output_to_sources": {
                    key: tuple(value) for key, value in output_to_sources.items()
                },
            },
        ),
        mapping,
    )


def _dimension(identifier: str, arguments: Mapping[str, Any]) -> Dimension:
    kind = arguments["dimension_type"]
    unit = arguments.get("unit", "deg" if kind == "angle" else "mm")
    value = (
        UnitValue.angle(arguments["value"], unit)
        if kind == "angle"
        else UnitValue.length(arguments["value"], unit)
    )
    return Dimension(
        id=identifier,
        kind=kind,
        value=value,
        entity_ids=tuple(arguments.get("entity_ids", ())),
        references=tuple(
            PointReference.model_validate(reference)
            for reference in arguments.get("references", ())
        ),
    )


def _constraint(identifier: str, arguments: Mapping[str, Any]) -> Constraint:
    return Constraint(
        id=identifier,
        kind=arguments["constraint_type"],
        entity_ids=tuple(arguments.get("entity_ids", ())),
        references=tuple(
            PointReference.model_validate(reference)
            for reference in arguments.get("references", ())
        ),
    )


def _updated_document(
    document: Mapping[str, Any],
    *,
    request: Mapping[str, Any],
    sketch: Sketch,
    workplane: Mapping[str, Any],
    mapping: Mapping[str, Any],
) -> dict[str, Any]:
    result = copy.deepcopy(dict(document))
    document_id = str(
        result.get(
            "id",
            result.get("document_id", f"document-{request['generation']}"),
        )
    )
    result["id"] = document_id
    result["document_id"] = document_id
    result["name"] = str(result.get("name", f"Sketch document {document_id}"))
    result["schema_version"] = 2
    result["canonical_length_unit"] = "mm"
    result["canonical_angle_unit"] = "deg"
    result["artifact_schema"] = "lattice.sketch_execution.v1"
    result["generation"] = request["generation"]
    serialized_sketch = sketch.model_dump(mode="json")
    result["sketch"] = serialized_sketch
    result["workplane"] = copy.deepcopy(dict(workplane))
    history = list(result.get("entity_mapping_history", ()))
    history.append(copy.deepcopy(dict(mapping)))
    result["entity_mapping_history"] = history
    result["frames"] = _upsert_collection(
        result,
        "frames",
        {
            "id": workplane["id"],
            "origin_mm": copy.deepcopy(workplane["origin"]),
            "x_axis": copy.deepcopy(workplane["x_axis"]),
            "y_axis": copy.deepcopy(workplane["y_axis"]),
            "z_axis": copy.deepcopy(workplane["normal"]),
        },
    )
    if sketch.body_id is not None:
        result["bodies"] = _upsert_collection(
            result,
            "bodies",
            {
                "id": sketch.body_id,
                "name": f"Body {sketch.body_id}",
                "frame_id": sketch.frame_id,
            },
        )
    else:
        result.setdefault("bodies", [])
    result["sketches"] = _upsert_collection(
        result,
        "sketches",
        serialized_sketch,
    )
    result.setdefault("features", [])
    result.setdefault("selectors", [])
    result.setdefault("outputs", [])
    raw_metadata = result.get("metadata", {})
    metadata = copy.deepcopy(dict(raw_metadata)) if isinstance(raw_metadata, Mapping) else {}
    metadata["sketch_execution"] = {
        "entity_mapping_history": copy.deepcopy(history),
        "generation": request["generation"],
        "sketch_id": sketch.id,
    }
    result["metadata"] = metadata
    core = {
        field: result[field]
        for field in ParametricDocument.model_fields
    }
    validated = ParametricDocument.model_validate(core).to_dict()
    for field, value in validated.items():
        result[field] = value
    result["document_id"] = result["id"]
    return result


def _upsert_collection(
    document: Mapping[str, Any],
    key: str,
    record: Mapping[str, Any],
) -> list[dict[str, Any]]:
    records = _collection_records(document, key) if key in document else []
    identifier = record.get("id")
    if not isinstance(identifier, str):
        raise ValueError(f"document {key} record requires a stable ID")
    matching = [index for index, item in enumerate(records) if item.get("id") == identifier]
    if len(matching) > 1:
        raise ValueError(f"document {key} contains duplicate ID {identifier!r}")
    serialized = copy.deepcopy(dict(record))
    if matching:
        records[matching[0]] = serialized
    else:
        records.append(serialized)
    return sorted(records, key=lambda item: str(item.get("id", "")))


def _preview_scene(sketch: Sketch, workplane: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "frame": copy.deepcopy(dict(workplane)),
        "sketch_id": sketch.id,
        "entities": [entity.model_dump(mode="json") for entity in sketch.entities],
    }


def _reference_bounds(sketch: Sketch) -> dict[str, list[float]] | None:
    points: list[tuple[float, float]] = []
    for entity in sketch.entities:
        if isinstance(entity, LineEntity):
            points.extend((entity.start.as_tuple(), entity.end.as_tuple()))
        elif isinstance(entity, CircleEntity):
            points.extend((
                (entity.center.x - entity.radius_mm, entity.center.y - entity.radius_mm),
                (entity.center.x + entity.radius_mm, entity.center.y + entity.radius_mm),
            ))
        elif isinstance(entity, ArcEntity):
            start = math.atan2(
                entity.start.y - entity.center.y,
                entity.start.x - entity.center.x,
            )
            direction = -1.0 if entity.clockwise else 1.0
            for index in range(33):
                angle = start + direction * math.radians(entity.sweep_degrees) * index / 32
                points.append((
                    entity.center.x + entity.radius_mm * math.cos(angle),
                    entity.center.y + entity.radius_mm * math.sin(angle),
                ))
        elif isinstance(entity, SplineEntity):
            control = entity.interpolation_points or entity.control_points
            points.extend(point.as_tuple() for point in control)
    if not points:
        return None
    return {
        "min": [min(point[0] for point in points), min(point[1] for point in points)],
        "max": [max(point[0] for point in points), max(point[1] for point in points)],
    }


__all__ = ["execute_sketch_call"]
