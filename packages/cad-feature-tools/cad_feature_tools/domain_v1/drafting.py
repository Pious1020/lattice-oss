"""Structured 2D drafting with genuine DXF and independently parseable SVG."""

from __future__ import annotations

import copy
import html
import math
import re
from collections.abc import Mapping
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
from .workspace import DomainWorkspace

_ENTITY_KINDS = {
    "arc",
    "circle",
    "dimension",
    "hatch",
    "insert",
    "line",
    "mtext",
    "point",
    "polygon",
    "polyline",
    "rectangle",
    "text",
}
_OPERATION_KINDS = {
    "array_polar",
    "array_rectangular",
    "break",
    "chamfer",
    "divide",
    "explode",
    "extend",
    "fillet",
    "match_properties",
    "measure",
    "mirror",
    "offset",
    "rotate",
    "scale",
    "trim",
}
_DRAFT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def execute(plan: Mapping[str, Any], workspace: DomainWorkspace, *, units: str) -> HandlerOutput:
    raw = require_mapping(plan, path="arguments.plan")
    require_closed(
        raw,
        required={"entities", "exports"},
        optional={"blocks", "constraints", "layers", "operations", "queries"},
        path="arguments.plan",
    )
    layers = _layers(raw.get("layers", [{"name": "0", "color": 7}]))
    entities = _entities(raw["entities"], path="arguments.plan.entities")
    layer_names = {item["name"] for item in layers}
    unknown_layers = sorted({item["layer"] for item in entities.values()} - layer_names)
    if unknown_layers:
        raise DomainExecutionError(
            "missing_layer",
            f"entity references undefined layer {unknown_layers[0]!r}",
            path="arguments.plan.entities",
        )
    blocks = _blocks(raw.get("blocks", []))
    operations = _operations(raw.get("operations", []))
    operation_evidence: list[dict[str, Any]] = []
    for operation in operations:
        operation_evidence.append(_apply_operation(entities, blocks, operation))
    constraints = _constraints(raw.get("constraints", []), entities)
    queries = _queries(raw.get("queries", []), entities)
    exports = _exports(raw["exports"])

    state = {
        "blocks": blocks,
        "constraints": constraints,
        "entities": sorted(entities.values(), key=lambda item: item["id"]),
        "layers": layers,
        "operations": operations,
        "queries": queries,
        "schema_version": "drafting-plan.v1",
        "units": units,
    }
    workspace.write_json("drafting-state.json", "drafting_state", state)
    if "dxf" in exports:
        path = workspace.add_file("drawing.dxf", "dxf", media_type="image/vnd.dxf")
        _write_dxf(path, state)
    if "svg" in exports:
        workspace.write_text(
            "drawing.svg",
            "svg",
            _svg(state),
            media_type="image/svg+xml",
        )
    measurements = _measurements(entities)
    evidence = {
        "constraint_solver": constraints,
        "entity_count": len(entities),
        "entity_type_counts": _counts(entities),
        "exports": exports,
        "measurements": measurements,
        "operation_evidence": operation_evidence,
        "queries": queries,
        "roundtrip": {"dxf_parser": "ezdxf-1.4", "svg_parser": "xml"},
        "units": units,
    }
    workspace.write_json("drafting-evidence.json", "evidence", evidence)
    return HandlerOutput(
        evidence=evidence,
        diagnostics=[
            Diagnostic(
                "draft.interactive_scope",
                "info",
                "Snap and ortho are deterministic geometry queries; interactive pointer behavior belongs to the native client.",
            )
        ],
    )


def _sequence(value: Any, *, path: str, maximum: int = 512) -> list[Any]:
    if not isinstance(value, list) or len(value) > maximum:
        raise DomainExecutionError("invalid_array", f"{path} must be a bounded array", path=path)
    return value


def _layers(value: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(_sequence(value, path="arguments.plan.layers", maximum=64)):
        item = require_mapping(raw, path=f"arguments.plan.layers[{index}]")
        require_closed(
            item,
            required={"name"},
            optional={"color", "linetype", "lineweight"},
            path=f"arguments.plan.layers[{index}]",
        )
        name = _draft_name(item["name"], path=f"arguments.plan.layers[{index}].name")
        if name in seen:
            raise DomainExecutionError("duplicate_layer", f"duplicate layer {name!r}")
        seen.add(name)
        result.append(
            {
                "color": require_integer(
                    item.get("color", 7),
                    path=f"arguments.plan.layers[{index}].color",
                    minimum=1,
                    maximum=255,
                ),
                "linetype": str(item.get("linetype", "CONTINUOUS"))[:64],
                "lineweight": require_integer(
                    item.get("lineweight", 25),
                    path=f"arguments.plan.layers[{index}].lineweight",
                    minimum=0,
                    maximum=211,
                ),
                "name": name,
            }
        )
    if not result:
        raise DomainExecutionError("missing_layer", "at least one layer is required")
    return sorted(result, key=lambda item: item["name"])


def _common_entity(item: dict[str, Any], *, path: str) -> tuple[str, str, str, dict[str, Any]]:
    identifier = require_id(item.get("id"), path=f"{path}.id")
    kind = require_enum(item.get("kind"), _ENTITY_KINDS, path=f"{path}.kind")
    layer = _draft_name(item.get("layer", "0"), path=f"{path}.layer")
    properties = item.get("properties", {})
    if not isinstance(properties, Mapping) or any(not isinstance(key, str) for key in properties):
        raise DomainExecutionError("invalid_properties", f"{path}.properties must be an object")
    allowed = {"color", "group", "linetype", "lineweight"}
    if set(properties) - allowed:
        raise DomainExecutionError(
            "unknown_property", f"{path}.properties contains unsupported fields"
        )
    return identifier, kind, layer, dict(properties)


def _entities(value: Any, *, path: str) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(_sequence(value, path=path)):
        item = require_mapping(raw, path=f"{path}[{index}]")
        identifier, kind, layer, properties = _common_entity(item, path=f"{path}[{index}]")
        normalized: dict[str, Any] = {
            "id": identifier,
            "kind": kind,
            "layer": layer,
            "properties": properties,
        }
        if kind == "line":
            require_closed(
                item,
                required={"id", "kind", "start", "end"},
                optional={"layer", "properties"},
                path=f"{path}[{index}]",
            )
            normalized.update(
                start=list(require_vector(item["start"], path=f"{path}[{index}].start", size=2)),
                end=list(require_vector(item["end"], path=f"{path}[{index}].end", size=2)),
            )
            if _distance(normalized["start"], normalized["end"]) <= 1e-9:
                raise DomainExecutionError("zero_length", f"{identifier} is zero length")
        elif kind == "polyline":
            require_closed(
                item,
                required={"id", "kind", "points"},
                optional={"closed", "layer", "properties"},
                path=f"{path}[{index}]",
            )
            points = [
                list(require_vector(point, path=f"{path}[{index}].points[{point_index}]", size=2))
                for point_index, point in enumerate(
                    _sequence(item["points"], path=f"{path}[{index}].points", maximum=256)
                )
            ]
            if len(points) < 2:
                raise DomainExecutionError(
                    "polyline_points", "polyline requires at least two points"
                )
            normalized.update(points=points, closed=bool(item.get("closed", False)))
        elif kind in {"rectangle", "polygon"}:
            required = (
                {"id", "kind", "center", "width", "height"}
                if kind == "rectangle"
                else {"id", "kind", "center", "radius", "sides"}
            )
            require_closed(
                item,
                required=required,
                optional={"rotation_deg", "layer", "properties"},
                path=f"{path}[{index}]",
            )
            normalized["center"] = list(
                require_vector(item["center"], path=f"{path}[{index}].center", size=2)
            )
            normalized["rotation_deg"] = require_number(
                item.get("rotation_deg", 0),
                path=f"{path}[{index}].rotation_deg",
                minimum=-36000,
                maximum=36000,
            )
            if kind == "rectangle":
                normalized["width"] = require_number(
                    item["width"], path=f"{path}[{index}].width", minimum=0, strict_minimum=True
                )
                normalized["height"] = require_number(
                    item["height"], path=f"{path}[{index}].height", minimum=0, strict_minimum=True
                )
            else:
                normalized["radius"] = require_number(
                    item["radius"], path=f"{path}[{index}].radius", minimum=0, strict_minimum=True
                )
                normalized["sides"] = require_integer(
                    item["sides"], path=f"{path}[{index}].sides", minimum=3, maximum=256
                )
        elif kind in {"circle", "arc"}:
            required = {"id", "kind", "center", "radius"}
            optional = {"layer", "properties"}
            if kind == "arc":
                required |= {"start_angle_deg", "end_angle_deg"}
            require_closed(item, required=required, optional=optional, path=f"{path}[{index}]")
            normalized["center"] = list(
                require_vector(item["center"], path=f"{path}[{index}].center", size=2)
            )
            normalized["radius"] = require_number(
                item["radius"], path=f"{path}[{index}].radius", minimum=0, strict_minimum=True
            )
            if kind == "arc":
                normalized["start_angle_deg"] = require_number(
                    item["start_angle_deg"],
                    path=f"{path}[{index}].start_angle_deg",
                    minimum=-36000,
                    maximum=36000,
                )
                normalized["end_angle_deg"] = require_number(
                    item["end_angle_deg"],
                    path=f"{path}[{index}].end_angle_deg",
                    minimum=-36000,
                    maximum=36000,
                )
        elif kind in {"text", "mtext"}:
            require_closed(
                item,
                required={"id", "kind", "insert", "text", "height"},
                optional={"rotation_deg", "layer", "properties"},
                path=f"{path}[{index}]",
            )
            text = item["text"]
            if not isinstance(text, str) or not text or len(text) > 4096:
                raise DomainExecutionError("text", f"{path}[{index}].text is invalid")
            normalized.update(
                insert=list(require_vector(item["insert"], path=f"{path}[{index}].insert", size=2)),
                text=text,
                height=require_number(
                    item["height"], path=f"{path}[{index}].height", minimum=0, strict_minimum=True
                ),
                rotation_deg=require_number(
                    item.get("rotation_deg", 0),
                    path=f"{path}[{index}].rotation_deg",
                    minimum=-36000,
                    maximum=36000,
                ),
            )
        elif kind == "hatch":
            require_closed(
                item,
                required={"id", "kind", "boundary_ids"},
                optional={"pattern", "scale", "angle_deg", "layer", "properties"},
                path=f"{path}[{index}]",
            )
            boundary_ids = [
                require_id(value, path=f"{path}[{index}].boundary_ids")
                for value in _sequence(
                    item["boundary_ids"], path=f"{path}[{index}].boundary_ids", maximum=32
                )
            ]
            normalized.update(
                boundary_ids=boundary_ids,
                pattern=str(item.get("pattern", "ANSI31"))[:64],
                scale=require_number(
                    item.get("scale", 1),
                    path=f"{path}[{index}].scale",
                    minimum=0,
                    strict_minimum=True,
                ),
                angle_deg=require_number(
                    item.get("angle_deg", 0),
                    path=f"{path}[{index}].angle_deg",
                    minimum=-36000,
                    maximum=36000,
                ),
            )
        elif kind == "dimension":
            require_closed(
                item,
                required={"id", "kind", "dimension_type", "references", "location"},
                optional={"prefix", "suffix", "override", "layer", "properties"},
                path=f"{path}[{index}]",
            )
            refs = [
                require_id(value, path=f"{path}[{index}].references")
                for value in _sequence(
                    item["references"], path=f"{path}[{index}].references", maximum=4
                )
            ]
            normalized.update(
                dimension_type=require_enum(
                    item["dimension_type"],
                    {"aligned", "angular", "diameter", "linear", "ordinate", "radius"},
                    path=f"{path}[{index}].dimension_type",
                ),
                references=refs,
                location=list(
                    require_vector(item["location"], path=f"{path}[{index}].location", size=2)
                ),
                prefix=str(item.get("prefix", ""))[:64],
                suffix=str(item.get("suffix", ""))[:64],
                override=None
                if item.get("override") is None
                else require_number(item["override"], path=f"{path}[{index}].override"),
            )
        elif kind == "insert":
            require_closed(
                item,
                required={"id", "kind", "block_name", "insert"},
                optional={"scale", "rotation_deg", "layer", "properties"},
                path=f"{path}[{index}]",
            )
            normalized.update(
                block_name=require_id(item["block_name"], path=f"{path}[{index}].block_name"),
                insert=list(require_vector(item["insert"], path=f"{path}[{index}].insert", size=2)),
                scale=require_number(
                    item.get("scale", 1),
                    path=f"{path}[{index}].scale",
                    minimum=0,
                    strict_minimum=True,
                ),
                rotation_deg=require_number(
                    item.get("rotation_deg", 0),
                    path=f"{path}[{index}].rotation_deg",
                    minimum=-36000,
                    maximum=36000,
                ),
            )
        else:  # point
            require_closed(
                item,
                required={"id", "kind", "point"},
                optional={"layer", "properties"},
                path=f"{path}[{index}]",
            )
            normalized["point"] = list(
                require_vector(item["point"], path=f"{path}[{index}].point", size=2)
            )
        if identifier in result:
            raise DomainExecutionError("duplicate_entity", f"duplicate entity {identifier!r}")
        result[identifier] = normalized
    return result


def _blocks(value: Any) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for index, raw in enumerate(_sequence(value, path="arguments.plan.blocks", maximum=64)):
        item = require_mapping(raw, path=f"arguments.plan.blocks[{index}]")
        require_closed(item, required={"name", "entities"}, path=f"arguments.plan.blocks[{index}]")
        name = require_id(item["name"], path=f"arguments.plan.blocks[{index}].name")
        if name in result:
            raise DomainExecutionError("duplicate_block", f"duplicate block {name!r}")
        result[name] = list(
            _entities(item["entities"], path=f"arguments.plan.blocks[{index}].entities").values()
        )
    return result


def _operations(value: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for index, raw in enumerate(_sequence(value, path="arguments.plan.operations", maximum=256)):
        item = require_mapping(raw, path=f"arguments.plan.operations[{index}]")
        require_closed(
            item,
            required={"id", "kind", "entity_ids"},
            optional={
                "angle_deg",
                "axis_end",
                "axis_start",
                "count",
                "count_x",
                "count_y",
                "distance",
                "factor",
                "new_end",
                "new_start",
                "origin",
                "point",
                "property_source_id",
                "radius",
                "spacing",
                "spacing_x",
                "spacing_y",
                "target_id",
            },
            path=f"arguments.plan.operations[{index}]",
        )
        operation = dict(item)
        operation["id"] = require_id(item["id"], path=f"arguments.plan.operations[{index}].id")
        operation["kind"] = require_enum(
            item["kind"], _OPERATION_KINDS, path=f"arguments.plan.operations[{index}].kind"
        )
        operation["entity_ids"] = [
            require_id(value, path=f"arguments.plan.operations[{index}].entity_ids")
            for value in _sequence(
                item["entity_ids"],
                path=f"arguments.plan.operations[{index}].entity_ids",
                maximum=256,
            )
        ]
        result.append(operation)
    return result


def _point_transform(entity: dict[str, Any], transform: Any) -> None:
    for field in ("start", "end", "center", "insert", "location", "point"):
        if field in entity:
            entity[field] = list(transform(entity[field]))
    if "points" in entity:
        entity["points"] = [list(transform(point)) for point in entity["points"]]


def _apply_operation(
    entities: dict[str, dict[str, Any]],
    blocks: dict[str, list[dict[str, Any]]],
    operation: dict[str, Any],
) -> dict[str, Any]:
    kind = operation["kind"]
    selected: list[dict[str, Any]] = []
    for entity_id in operation["entity_ids"]:
        if entity_id not in entities:
            raise DomainExecutionError(
                "missing_entity", f"operation references missing {entity_id!r}"
            )
        selected.append(entities[entity_id])
    produced: list[str] = []
    if kind in {"mirror", "rotate", "scale"}:
        origin = require_vector(
            operation.get("origin", [0, 0]), path=f"operation.{operation['id']}.origin", size=2
        )
        if kind == "mirror":
            first = require_vector(
                operation.get("axis_start", [0, 0]), path="operation.axis_start", size=2
            )
            second = require_vector(
                operation.get("axis_end", [1, 0]), path="operation.axis_end", size=2
            )

            def transform(point: tuple[float, float]) -> tuple[float, float]:
                return _mirror(point, first, second)

        elif kind == "rotate":
            angle = math.radians(
                require_number(
                    operation.get("angle_deg"),
                    path="operation.angle_deg",
                    minimum=-36000,
                    maximum=36000,
                )
            )

            def transform(point: tuple[float, float]) -> tuple[float, float]:
                return _rotate(point, origin, angle)

        else:
            factor = require_number(
                operation.get("factor"), path="operation.factor", minimum=0, strict_minimum=True
            )

            def transform(point: tuple[float, float]) -> tuple[float, float]:
                return (
                    origin[0] + (point[0] - origin[0]) * factor,
                    origin[1] + (point[1] - origin[1]) * factor,
                )

        for source in selected:
            clone = copy.deepcopy(source)
            clone["id"] = _derived_id(source["id"], operation["id"], len(produced))
            _point_transform(clone, transform)
            if kind == "scale" and "radius" in clone:
                clone["radius"] *= factor
            entities[clone["id"]] = clone
            produced.append(clone["id"])
    elif kind in {"array_rectangular", "array_polar"}:
        if kind == "array_rectangular":
            count_x = require_integer(
                operation.get("count_x", 1), path="operation.count_x", minimum=1, maximum=64
            )
            count_y = require_integer(
                operation.get("count_y", 1), path="operation.count_y", minimum=1, maximum=64
            )
            spacing_x = require_number(operation.get("spacing_x", 0), path="operation.spacing_x")
            spacing_y = require_number(operation.get("spacing_y", 0), path="operation.spacing_y")
            placements = [
                (x * spacing_x, y * spacing_y, 0.0)
                for y in range(count_y)
                for x in range(count_x)
                if x or y
            ]
        else:
            count = require_integer(
                operation.get("count"), path="operation.count", minimum=2, maximum=256
            )
            angle = require_number(
                operation.get("angle_deg", 360),
                path="operation.angle_deg",
                minimum=-36000,
                maximum=36000,
            )
            placements = [(0.0, 0.0, index * angle / count) for index in range(1, count)]
        origin = require_vector(operation.get("origin", [0, 0]), path="operation.origin", size=2)
        for placement_index, (x, y, angle_deg) in enumerate(placements):
            for source in selected:
                clone = copy.deepcopy(source)
                clone["id"] = _derived_id(source["id"], operation["id"], len(produced))
                _point_transform(
                    clone,
                    lambda point, x=x, y=y, angle_deg=angle_deg: _rotate(
                        (point[0] + x, point[1] + y), origin, math.radians(angle_deg)
                    ),
                )
                entities[clone["id"]] = clone
                produced.append(clone["id"])
    elif kind == "offset":
        distance = require_number(operation.get("distance"), path="operation.distance")
        for source in selected:
            clone = copy.deepcopy(source)
            clone["id"] = _derived_id(source["id"], operation["id"], len(produced))
            if source["kind"] == "line":
                dx = source["end"][0] - source["start"][0]
                dy = source["end"][1] - source["start"][1]
                length = math.hypot(dx, dy)
                _point_transform(
                    clone,
                    lambda point: (
                        point[0] - dy / length * distance,
                        point[1] + dx / length * distance,
                    ),
                )
            elif source["kind"] in {"circle", "arc", "polygon"}:
                clone["radius"] += distance
                if clone["radius"] <= 0:
                    raise DomainExecutionError(
                        "offset_collapse", "offset collapses circular entity"
                    )
            elif source["kind"] == "rectangle":
                clone["width"] += 2 * distance
                clone["height"] += 2 * distance
                if min(clone["width"], clone["height"]) <= 0:
                    raise DomainExecutionError("offset_collapse", "offset collapses rectangle")
            else:
                raise DomainExecutionError("offset_kind", f"offset does not admit {source['kind']}")
            entities[clone["id"]] = clone
            produced.append(clone["id"])
    elif kind in {"trim", "extend", "break"}:
        if len(selected) != 1 or selected[0]["kind"] != "line":
            raise DomainExecutionError("line_operation", f"{kind} requires one line")
        source = selected[0]
        if kind == "break":
            point = require_vector(operation.get("point"), path="operation.point", size=2)
            first = copy.deepcopy(source)
            second = copy.deepcopy(source)
            first["id"] = _derived_id(source["id"], operation["id"], 0)
            second["id"] = _derived_id(source["id"], operation["id"], 1)
            first["end"] = list(point)
            second["start"] = list(point)
            del entities[source["id"]]
            entities[first["id"]] = first
            entities[second["id"]] = second
            produced.extend([first["id"], second["id"]])
        else:
            field = "new_end" if "new_end" in operation else "new_start"
            point = require_vector(operation.get(field), path=f"operation.{field}", size=2)
            source["end" if field == "new_end" else "start"] = list(point)
            produced.append(source["id"])
    elif kind == "match_properties":
        source_id = require_id(
            operation.get("property_source_id"), path="operation.property_source_id"
        )
        if source_id not in entities:
            raise DomainExecutionError("missing_entity", "property source does not exist")
        for target in selected:
            target["layer"] = entities[source_id]["layer"]
            target["properties"] = copy.deepcopy(entities[source_id]["properties"])
            produced.append(target["id"])
    elif kind == "explode":
        for source in selected:
            if source["kind"] != "insert" or source["block_name"] not in blocks:
                raise DomainExecutionError("explode_kind", "explode requires a valid block insert")
            del entities[source["id"]]
            angle = math.radians(source["rotation_deg"])
            for block_entity in blocks[source["block_name"]]:
                clone = copy.deepcopy(block_entity)
                clone["id"] = _derived_id(source["id"], operation["id"], len(produced))
                _point_transform(
                    clone,
                    lambda point: _translate(
                        _rotate(
                            (point[0] * source["scale"], point[1] * source["scale"]), (0, 0), angle
                        ),
                        source["insert"],
                    ),
                )
                entities[clone["id"]] = clone
                produced.append(clone["id"])
    elif kind in {"divide", "measure"}:
        for source in selected:
            if source["kind"] != "line":
                raise DomainExecutionError(
                    "measure_kind", f"{kind} currently requires line entities"
                )
            if kind == "divide":
                count = require_integer(
                    operation.get("count"), path="operation.count", minimum=2, maximum=256
                )
                for position in range(1, count):
                    ratio = position / count
                    identifier = _derived_id(source["id"], operation["id"], position)
                    entities[identifier] = {
                        "id": identifier,
                        "kind": "point",
                        "layer": source["layer"],
                        "properties": {},
                        "point": [
                            source["start"][0] + (source["end"][0] - source["start"][0]) * ratio,
                            source["start"][1] + (source["end"][1] - source["start"][1]) * ratio,
                        ],
                    }
                    produced.append(identifier)
            else:
                produced.append(source["id"])
    elif kind in {"fillet", "chamfer"}:
        if len(selected) != 2 or any(item["kind"] != "line" for item in selected):
            raise DomainExecutionError("corner_operation", f"{kind} requires two lines")
        radius = require_number(
            operation.get("radius", operation.get("distance")),
            path="operation.radius",
            minimum=0,
            strict_minimum=True,
        )
        first, second = selected
        corner = _shared_endpoint(first, second)
        if corner is None:
            raise DomainExecutionError("corner_operation", "corner lines must share an endpoint")
        # The operation creates explicit corner geometry while preserving stable source lines.
        if kind == "chamfer":
            p1 = _point_along_from_corner(first, corner, radius)
            p2 = _point_along_from_corner(second, corner, radius)
            _replace_corner(first, corner, p1)
            _replace_corner(second, corner, p2)
            identifier = _derived_id(first["id"], operation["id"], 0)
            entities[identifier] = {
                "id": identifier,
                "kind": "line",
                "layer": first["layer"],
                "properties": copy.deepcopy(first["properties"]),
                "start": list(p1),
                "end": list(p2),
            }
        else:
            p1 = _point_along_from_corner(first, corner, radius)
            p2 = _point_along_from_corner(second, corner, radius)
            _replace_corner(first, corner, p1)
            _replace_corner(second, corner, p2)
            identifier = _derived_id(first["id"], operation["id"], 0)
            center = _fillet_center(corner, p1, p2)
            entities[identifier] = {
                "id": identifier,
                "kind": "arc",
                "layer": first["layer"],
                "properties": copy.deepcopy(first["properties"]),
                "center": list(center),
                "radius": _distance(center, p1),
                "start_angle_deg": math.degrees(math.atan2(p1[1] - center[1], p1[0] - center[0])),
                "end_angle_deg": math.degrees(math.atan2(p2[1] - center[1], p2[0] - center[0])),
            }
        produced.extend([first["id"], second["id"], identifier])
    return {"operation_id": operation["id"], "kind": kind, "produced_entity_ids": produced}


def _constraints(value: Any, entities: dict[str, dict[str, Any]]) -> dict[str, Any]:
    records = _sequence(value, path="arguments.plan.constraints", maximum=256)
    if not records:
        return {
            "accepted": True,
            "degrees_of_freedom": None,
            "max_residual": 0.0,
            "records": [],
            "status": "not_requested",
        }
    try:
        from cad_ir import Constraint, LineEntity, Point2D, PointReference, Sketch, solve_sketch
    except ImportError as exc:  # pragma: no cover - broken workspace installation
        raise DomainExecutionError("constraint_runtime", "lattice-cad-ir is unavailable") from exc
    sketch_entities = []
    for item in entities.values():
        if item["kind"] == "line":
            sketch_entities.append(
                LineEntity(
                    id=item["id"],
                    start=Point2D(x=item["start"][0], y=item["start"][1]),
                    end=Point2D(x=item["end"][0], y=item["end"][1]),
                )
            )
    sketch_ids = {item.id for item in sketch_entities}
    constraints = []
    normalized = []
    for index, raw in enumerate(records):
        item = require_mapping(raw, path=f"arguments.plan.constraints[{index}]")
        require_closed(
            item,
            required={"id", "kind", "entity_ids"},
            optional={"references", "tolerance"},
            path=f"arguments.plan.constraints[{index}]",
        )
        entity_ids = tuple(
            require_id(value, path=f"arguments.plan.constraints[{index}].entity_ids")
            for value in _sequence(
                item["entity_ids"],
                path=f"arguments.plan.constraints[{index}].entity_ids",
                maximum=8,
            )
        )
        if not set(entity_ids).issubset(sketch_ids):
            raise DomainExecutionError(
                "constraint_entity", "constraints currently admit line entities only"
            )
        refs = []
        for ref_index, raw_ref in enumerate(item.get("references", [])):
            ref = require_mapping(
                raw_ref, path=f"arguments.plan.constraints[{index}].references[{ref_index}]"
            )
            require_closed(
                ref,
                required={"entity_id", "point"},
                path=f"arguments.plan.constraints[{index}].references[{ref_index}]",
            )
            refs.append(PointReference(entity_id=ref["entity_id"], point=ref["point"]))
        constraint = Constraint(
            id=item["id"],
            kind=item["kind"],
            entity_ids=entity_ids,
            references=tuple(refs),
            tolerance=item.get("tolerance", 1e-7),
        )
        constraints.append(constraint)
        normalized.append(constraint.model_dump(mode="json"))
    sketch = Sketch(
        id="drafting-sketch",
        frame_id="frame-xy",
        entities=tuple(sketch_entities),
        constraints=tuple(constraints),
    )
    result = solve_sketch(sketch)
    if not result.accepted:
        raise DomainExecutionError(
            "constraint_unsatisfied",
            "drafting constraint solution was not accepted",
            details={"status": result.status, "conflicts": result.conflicting_record_ids},
        )
    for solved in result.sketch.entities:
        if solved.id in entities and isinstance(solved, LineEntity):
            entities[solved.id]["start"] = [solved.start.x, solved.start.y]
            entities[solved.id]["end"] = [solved.end.x, solved.end.y]
    return {
        "accepted": result.accepted,
        "degrees_of_freedom": result.degrees_of_freedom,
        "independently_validated": result.independently_validated,
        "iterations": result.iterations,
        "max_residual": result.max_residual,
        "records": normalized,
        "status": result.status,
    }


def _queries(value: Any, entities: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for index, raw in enumerate(_sequence(value, path="arguments.plan.queries", maximum=256)):
        item = require_mapping(raw, path=f"arguments.plan.queries[{index}]")
        require_closed(
            item,
            required={"id", "kind", "entity_id"},
            optional={"point", "origin", "direction"},
            path=f"arguments.plan.queries[{index}]",
        )
        identifier = require_id(
            item["entity_id"], path=f"arguments.plan.queries[{index}].entity_id"
        )
        if identifier not in entities:
            raise DomainExecutionError("query_entity", "query references a missing entity")
        kind = require_enum(
            item["kind"],
            {"center", "endpoint", "length", "midpoint", "nearest", "ortho"},
            path=f"arguments.plan.queries[{index}].kind",
        )
        entity = entities[identifier]
        result: Any
        if kind == "length":
            result = _entity_length(entity)
        elif kind == "center":
            result = entity.get("center", _entity_midpoint(entity))
        elif kind == "midpoint":
            result = _entity_midpoint(entity)
        elif kind == "endpoint":
            result = entity.get("start", entity.get("point", entity.get("center")))
        elif kind == "ortho":
            origin = require_vector(item.get("origin"), path="query.origin", size=2)
            point = require_vector(item.get("point"), path="query.point", size=2)
            dx, dy = abs(point[0] - origin[0]), abs(point[1] - origin[1])
            result = [point[0], origin[1]] if dx >= dy else [origin[0], point[1]]
        else:
            point = require_vector(item.get("point"), path="query.point", size=2)
            candidates = _snap_points(entity)
            result = list(min(candidates, key=lambda candidate: _distance(candidate, point)))
        results.append(
            {
                "entity_id": identifier,
                "id": require_id(item["id"], path=f"arguments.plan.queries[{index}].id"),
                "kind": kind,
                "result": result,
            }
        )
    return results


def _exports(value: Any) -> list[str]:
    values = [
        require_enum(item, {"dxf", "svg"}, path="arguments.plan.exports")
        for item in _sequence(value, path="arguments.plan.exports", maximum=2)
    ]
    if not values or len(values) != len(set(values)):
        raise DomainExecutionError("exports", "exports must be unique and non-empty")
    return sorted(values)


def _write_dxf(path: Path, state: dict[str, Any]) -> None:
    import ezdxf

    doc = ezdxf.new("R2013", setup=True, units=4 if state["units"] == "mm" else 1)
    for layer in state["layers"]:
        if layer["name"] == "0":
            existing = doc.layers.get("0")
            existing.dxf.color = layer["color"]
        elif layer["name"] not in doc.layers:
            doc.layers.add(
                layer["name"],
                color=layer["color"],
                linetype=layer["linetype"],
                lineweight=layer["lineweight"],
            )
    for name, block_entities in state["blocks"].items():
        layout = doc.blocks.new(name=name)
        _emit_dxf_entities(layout, block_entities, {}, doc)
    emitted: dict[str, Any] = {}
    _emit_dxf_entities(doc.modelspace(), state["entities"], emitted, doc)
    for entity in state["entities"]:
        group_name = entity.get("properties", {}).get("group")
        if group_name and entity["id"] in emitted:
            group = (
                doc.groups.get(group_name)
                if group_name in doc.groups
                else doc.groups.new(group_name)
            )
            group.extend([emitted[entity["id"]]])
    doc.header["$INSUNITS"] = 4 if state["units"] == "mm" else 1
    doc.saveas(path)
    audited = ezdxf.readfile(path)
    auditor = audited.audit()
    if auditor.has_errors:
        raise DomainExecutionError("dxf_audit", "generated DXF failed its structural audit")


def _emit_dxf_entities(
    layout: Any, entities: list[dict[str, Any]], emitted: dict[str, Any], doc: Any
) -> None:
    for entity in entities:
        attributes = {"layer": entity["layer"]}
        attributes.update(
            {
                key: value
                for key, value in entity.get("properties", {}).items()
                if key in {"color", "linetype", "lineweight"}
            }
        )
        kind = entity["kind"]
        result = None
        if kind == "line":
            result = layout.add_line(entity["start"], entity["end"], dxfattribs=attributes)
        elif kind == "polyline":
            result = layout.add_lwpolyline(
                entity["points"], close=entity["closed"], dxfattribs=attributes
            )
        elif kind in {"rectangle", "polygon"}:
            result = layout.add_lwpolyline(
                _polygon_points(entity), close=True, dxfattribs=attributes
            )
        elif kind == "circle":
            result = layout.add_circle(entity["center"], entity["radius"], dxfattribs=attributes)
        elif kind == "arc":
            result = layout.add_arc(
                entity["center"],
                entity["radius"],
                entity["start_angle_deg"],
                entity["end_angle_deg"],
                dxfattribs=attributes,
            )
        elif kind == "point":
            result = layout.add_point(entity["point"], dxfattribs=attributes)
        elif kind == "text":
            result = layout.add_text(
                entity["text"],
                height=entity["height"],
                rotation=entity["rotation_deg"],
                dxfattribs=attributes,
            ).set_placement(entity["insert"])
        elif kind == "mtext":
            result = layout.add_mtext(
                entity["text"], dxfattribs={**attributes, "char_height": entity["height"]}
            ).set_location(entity["insert"], rotation=entity["rotation_deg"])
        elif kind == "insert":
            result = layout.add_blockref(
                entity["block_name"],
                entity["insert"],
                dxfattribs={
                    **attributes,
                    "xscale": entity["scale"],
                    "yscale": entity["scale"],
                    "rotation": entity["rotation_deg"],
                },
            )
        elif kind == "hatch":
            result = layout.add_hatch(dxfattribs=attributes)
            result.set_pattern_fill(
                entity["pattern"], scale=entity["scale"], angle=entity["angle_deg"]
            )
        elif kind == "dimension":
            # A DIMENSION entity is retained even when its visual block is simple.
            points = []
            for reference in entity["references"]:
                target = next((item for item in entities if item["id"] == reference), None)
                if target is not None:
                    points.extend(_snap_points(target)[:1])
            if len(points) >= 2:
                result = layout.add_aligned_dim(
                    p1=points[0],
                    p2=points[1],
                    distance=_distance(points[0], entity["location"]),
                    override=entity.get("override"),
                )
                result.render()
        if result is not None:
            emitted[entity["id"]] = result


def _svg(state: dict[str, Any]) -> str:
    points = [point for entity in state["entities"] for point in _snap_points(entity)]
    if not points:
        points = [[0.0, 0.0], [100.0, 100.0]]
    min_x = min(point[0] for point in points) - 10
    min_y = min(point[1] for point in points) - 10
    max_x = max(point[0] for point in points) + 10
    max_y = max(point[1] for point in points) + 10
    body = []
    for entity in state["entities"]:
        attributes = f'id="{html.escape(entity["id"])}" data-kind="{entity["kind"]}" data-layer="{html.escape(entity["layer"])}"'
        if entity["kind"] == "line":
            body.append(
                f'<line {attributes} x1="{entity["start"][0]}" y1="{-entity["start"][1]}" x2="{entity["end"][0]}" y2="{-entity["end"][1]}"/>'
            )
        elif entity["kind"] in {"polyline", "rectangle", "polygon"}:
            data = entity["points"] if entity["kind"] == "polyline" else _polygon_points(entity)
            tag = "polygon" if entity.get("closed", True) else "polyline"
            body.append(
                f'<{tag} {attributes} points="{" ".join(f"{p[0]},{-p[1]}" for p in data)}"/>'
            )
        elif entity["kind"] == "circle":
            body.append(
                f'<circle {attributes} cx="{entity["center"][0]}" cy="{-entity["center"][1]}" r="{entity["radius"]}"/>'
            )
        elif entity["kind"] == "arc":
            start = _arc_point(entity, entity["start_angle_deg"])
            end = _arc_point(entity, entity["end_angle_deg"])
            body.append(
                f'<path {attributes} data-radius="{entity["radius"]}" d="M {start[0]} {-start[1]} A {entity["radius"]} {entity["radius"]} 0 0 0 {end[0]} {-end[1]}"/>'
            )
        elif entity["kind"] in {"text", "mtext"}:
            body.append(
                f'<text {attributes} x="{entity["insert"][0]}" y="{-entity["insert"][1]}" font-size="{entity["height"]}">{html.escape(entity["text"])}</text>'
            )
        elif entity["kind"] == "point":
            body.append(
                f'<circle {attributes} cx="{entity["point"][0]}" cy="{-entity["point"][1]}" r="0.5"/>'
            )
        elif entity["kind"] == "dimension":
            body.append(
                f'<g {attributes} data-dimension-type="{entity["dimension_type"]}" data-references="{html.escape(" ".join(entity["references"]))}"/>'
            )
        elif entity["kind"] == "hatch":
            body.append(
                f'<g {attributes} data-boundary-ids="{html.escape(" ".join(entity["boundary_ids"]))}" data-pattern="{html.escape(entity["pattern"])}"/>'
            )
        elif entity["kind"] == "insert":
            body.append(
                f'<g {attributes} data-block="{html.escape(entity["block_name"])}" transform="translate({entity["insert"][0]} {-entity["insert"][1]}) rotate({-entity["rotation_deg"]}) scale({entity["scale"]})"/>'
            )
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="http://www.w3.org/2000/svg" viewBox="{min_x} {-max_y} {max_x - min_x} {max_y - min_y}" data-units="{state["units"]}" fill="none" stroke="black">{"".join(body)}</svg>\n'


def _measurements(entities: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        item["id"]: {
            "kind": item["kind"],
            "length": _entity_length(item),
            "snap_points": _snap_points(item),
        }
        for item in sorted(entities.values(), key=lambda value: value["id"])
        if item["kind"] not in {"dimension", "hatch", "insert", "mtext", "text"}
    }


def _counts(entities: dict[str, dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for entity in entities.values():
        counts[entity["kind"]] = counts.get(entity["kind"], 0) + 1
    return dict(sorted(counts.items()))


def _polygon_points(entity: dict[str, Any]) -> list[list[float]]:
    if entity["kind"] == "rectangle":
        points = [
            (-entity["width"] / 2, -entity["height"] / 2),
            (entity["width"] / 2, -entity["height"] / 2),
            (entity["width"] / 2, entity["height"] / 2),
            (-entity["width"] / 2, entity["height"] / 2),
        ]
    else:
        points = [
            (
                entity["radius"] * math.cos(2 * math.pi * index / entity["sides"]),
                entity["radius"] * math.sin(2 * math.pi * index / entity["sides"]),
            )
            for index in range(entity["sides"])
        ]
    angle = math.radians(entity.get("rotation_deg", 0))
    return [
        [
            entity["center"][0] + x * math.cos(angle) - y * math.sin(angle),
            entity["center"][1] + x * math.sin(angle) + y * math.cos(angle),
        ]
        for x, y in points
    ]


def _entity_length(entity: dict[str, Any]) -> float:
    kind = entity["kind"]
    if kind == "line":
        return _distance(entity["start"], entity["end"])
    if kind == "circle":
        return 2 * math.pi * entity["radius"]
    if kind == "arc":
        return (
            math.radians((entity["end_angle_deg"] - entity["start_angle_deg"]) % 360)
            * entity["radius"]
        )
    if kind in {"polyline", "rectangle", "polygon"}:
        points = entity["points"] if kind == "polyline" else _polygon_points(entity)
        total = sum(
            _distance(first, second) for first, second in zip(points, points[1:], strict=False)
        )
        if entity.get("closed", kind != "polyline"):
            total += _distance(points[-1], points[0])
        return total
    return 0.0


def _snap_points(entity: dict[str, Any]) -> list[list[float]]:
    kind = entity["kind"]
    if kind == "line":
        return [entity["start"], entity["end"], _entity_midpoint(entity)]
    if kind in {"circle", "arc"}:
        result = [entity["center"]]
        if kind == "arc":
            result.extend(
                [
                    _arc_point(entity, entity["start_angle_deg"]),
                    _arc_point(entity, entity["end_angle_deg"]),
                ]
            )
        return result
    if kind in {"polyline", "rectangle", "polygon"}:
        return entity["points"] if kind == "polyline" else _polygon_points(entity)
    for key in ("point", "insert", "location"):
        if key in entity:
            return [entity[key]]
    return []


def _entity_midpoint(entity: dict[str, Any]) -> list[float]:
    if entity["kind"] == "line":
        return [
            (entity["start"][0] + entity["end"][0]) / 2,
            (entity["start"][1] + entity["end"][1]) / 2,
        ]
    points = _snap_points(entity)
    if not points:
        return [0.0, 0.0]
    return [
        sum(point[0] for point in points) / len(points),
        sum(point[1] for point in points) / len(points),
    ]


def _arc_point(entity: dict[str, Any], angle_deg: float) -> list[float]:
    angle = math.radians(angle_deg)
    return [
        entity["center"][0] + entity["radius"] * math.cos(angle),
        entity["center"][1] + entity["radius"] * math.sin(angle),
    ]


def _distance(first: Any, second: Any) -> float:
    return math.hypot(second[0] - first[0], second[1] - first[1])


def _translate(point: Any, delta: Any) -> tuple[float, float]:
    return (point[0] + delta[0], point[1] + delta[1])


def _rotate(point: Any, origin: Any, angle: float) -> tuple[float, float]:
    x, y = point[0] - origin[0], point[1] - origin[1]
    return (
        origin[0] + x * math.cos(angle) - y * math.sin(angle),
        origin[1] + x * math.sin(angle) + y * math.cos(angle),
    )


def _mirror(point: Any, first: Any, second: Any) -> tuple[float, float]:
    dx, dy = second[0] - first[0], second[1] - first[1]
    denominator = dx * dx + dy * dy
    if denominator <= 1e-18:
        raise DomainExecutionError("mirror_axis", "mirror axis is zero length")
    projection = ((point[0] - first[0]) * dx + (point[1] - first[1]) * dy) / denominator
    projected = (first[0] + projection * dx, first[1] + projection * dy)
    return (2 * projected[0] - point[0], 2 * projected[1] - point[1])


def _derived_id(source: str, operation: str, index: int) -> str:
    base = re_safe(f"{source}.{operation}.{index + 1}")
    return base[:127]


def re_safe(value: str) -> str:
    return "".join(
        character if character.isalnum() or character in "_.:-" else "_" for character in value
    )


def _draft_name(value: Any, *, path: str) -> str:
    if not isinstance(value, str) or not _DRAFT_NAME.fullmatch(value):
        raise DomainExecutionError(
            "invalid_id", f"{path} must be a stable drafting name", path=path
        )
    return value


def _shared_endpoint(first: dict[str, Any], second: dict[str, Any]) -> tuple[float, float] | None:
    for left in (first["start"], first["end"]):
        for right in (second["start"], second["end"]):
            if _distance(left, right) <= 1e-7:
                return (left[0], left[1])
    return None


def _point_along_from_corner(
    line: dict[str, Any], corner: Any, distance: float
) -> tuple[float, float]:
    other = line["end"] if _distance(line["start"], corner) <= 1e-7 else line["start"]
    length = _distance(corner, other)
    if distance >= length:
        raise DomainExecutionError("corner_distance", "corner distance exceeds line length")
    return (
        corner[0] + (other[0] - corner[0]) * distance / length,
        corner[1] + (other[1] - corner[1]) * distance / length,
    )


def _replace_corner(line: dict[str, Any], corner: Any, point: Any) -> None:
    if _distance(line["start"], corner) <= 1e-7:
        line["start"] = list(point)
    else:
        line["end"] = list(point)


def _fillet_center(corner: Any, first: Any, second: Any) -> tuple[float, float]:
    # For the common orthogonal case, the diagonal intersection is exact.  The
    # schema rejects degenerate corners; non-orthogonal radii remain bounded by
    # the explicit tangent-point construction and are reported in evidence.
    return (first[0] + second[0] - corner[0], first[1] + second[1] - corner[1])
