"""Model-linked technical drawings with structured and vector semantics."""

from __future__ import annotations

import html
import math
import os
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .contracts import (
    Diagnostic,
    DomainExecutionError,
    HandlerOutput,
    require_closed,
    require_enum,
    require_id,
    require_mapping,
    require_number,
    require_sha256,
    require_vector,
    sha256_file,
)
from .workspace import DomainWorkspace

_SHEETS = {
    "a0": (841.0, 1189.0),
    "a1": (594.0, 841.0),
    "a2": (420.0, 594.0),
    "a3": (297.0, 420.0),
    "a4": (210.0, 297.0),
    "letter": (215.9, 279.4),
    "tabloid": (279.4, 431.8),
}
_VIEW_TYPES = {"aligned", "base", "break", "detail", "isometric", "projected", "section"}
_DIMENSION_TYPES = {
    "angular",
    "diameter",
    "hole_callout",
    "linear",
    "ordinate",
    "radial",
}
_ANNOTATION_TYPES = {
    "center_mark",
    "centerline",
    "datum",
    "gdt",
    "mbd",
    "note",
    "surface_finish",
}


def execute(
    plan: Mapping[str, Any],
    workspace: DomainWorkspace,
    *,
    units: str,
    input_artifacts: Sequence[Mapping[str, str]] = (),
    artifact_resolver: Callable[[str, str, str], Path] | None = None,
) -> HandlerOutput:
    raw = require_mapping(plan, path="arguments.plan")
    require_closed(
        raw,
        required={
            "annotations",
            "dimensions",
            "exports",
            "model",
            "revision_table",
            "sheet",
            "title_block",
            "views",
        },
        path="arguments.plan",
    )
    bindings = {item["artifact_id"]: dict(item) for item in input_artifacts}
    model, shape = _model(
        raw["model"],
        bindings=bindings,
        artifact_resolver=artifact_resolver,
    )
    sheet = _sheet(raw["sheet"])
    title_block = _title_block(raw["title_block"])
    views, view_svgs, view_evidence = _views(raw["views"], shape=shape, sheet=sheet)
    dimensions = _dimensions(raw["dimensions"], sheet=sheet)
    annotations = _annotations(raw["annotations"], views=views)
    revisions = _revisions(raw["revision_table"])
    exports = _exports(raw["exports"])
    state = {
        "annotations": annotations,
        "dimensions": dimensions,
        "model": model,
        "revision_table": revisions,
        "schema_version": "technical-drawing-plan.v1",
        "sheet": sheet,
        "title_block": title_block,
        "units": units,
        "views": views,
    }
    workspace.write_json("drawing-state.json", "drawing-state", state)
    svg_text = _svg(state, view_svgs)
    if "svg" in exports:
        workspace.write_text("drawing.svg", "svg", svg_text, media_type="image/svg+xml")
    if "dxf" in exports:
        dxf = workspace.add_file("drawing.dxf", "dxf", media_type="image/vnd.dxf")
        dxf_evidence = _write_dxf(dxf, state)
    else:
        dxf_evidence = {"status": "not_requested"}
    if "pdf" in exports:
        pdf = workspace.add_file("drawing.pdf", "pdf", media_type="application/pdf")
        pdf.write_bytes(_pdf(state))
        os.chmod(pdf, 0o600)
        _validate_pdf(pdf)
    evidence = {
        "annotation_counts": _counts(annotations, "type"),
        "dimension_counts": _counts(dimensions, "type"),
        "dxf_roundtrip": dxf_evidence,
        "exports": exports,
        "model_binding": {
            "artifact_id": model["artifact_id"],
            "sha256": model["sha256"],
            "verified": True,
        },
        "pdf_parse_contract": "pdf-1.4-xref-and-content-stream",
        "revision_count": len(revisions),
        "sheet_mm": [sheet["width_mm"], sheet["height_mm"]],
        "structured_semantics": {
            "gdt": any(item["type"] == "gdt" for item in annotations),
            "mbd": any(item["type"] == "mbd" for item in annotations),
            "revision_table": bool(revisions),
            "title_block": True,
        },
        "view_evidence": view_evidence,
    }
    workspace.write_json("drawing-evidence.json", "evidence", evidence)
    return HandlerOutput(
        evidence=evidence,
        diagnostics=[
            Diagnostic(
                "drawing.semantic_artifact",
                "info",
                "Drawing proof is linked structured state plus parseable vector output; rendered pixels are never sole evidence.",
            )
        ],
    )


def _model(
    value: Any,
    *,
    bindings: Mapping[str, Mapping[str, str]],
    artifact_resolver: Callable[[str, str, str], Path] | None,
) -> tuple[dict[str, Any], Any]:
    import cadquery as cq

    item = require_mapping(value, path="arguments.plan.model")
    require_closed(
        item,
        required={"artifact_id", "format", "sha256"},
        path="arguments.plan.model",
    )
    artifact_id = require_id(item["artifact_id"], path="arguments.plan.model.artifact_id")
    expected = require_sha256(item["sha256"], path="arguments.plan.model.sha256")
    format_name = require_enum(item["format"], {"iges", "step"}, path="arguments.plan.model.format")
    binding = bindings.get(artifact_id)
    if binding is None or binding["sha256"] != expected or artifact_resolver is None:
        raise DomainExecutionError("drawing_model", "drawing model artifact is not admitted")
    source = artifact_resolver(artifact_id, expected, binding["media_type"])
    if source.is_symlink() or not source.is_file() or sha256_file(source) != expected:
        raise DomainExecutionError("drawing_model", "drawing model artifact changed")
    shape = (
        cq.importers.importStep(str(source)).val() if format_name == "step" else _read_iges(source)
    )
    if not shape.isValid() or not shape.Solids():
        raise DomainExecutionError("drawing_model", "drawing model is not a valid solid")
    box = shape.BoundingBox()
    return (
        {
            "artifact_id": artifact_id,
            "bounds_mm": {
                "maximum": [box.xmax, box.ymax, box.zmax],
                "minimum": [box.xmin, box.ymin, box.zmin],
            },
            "format": format_name,
            "sha256": expected,
            "solid_count": len(shape.Solids()),
        },
        shape,
    )


def _read_iges(path: Path) -> Any:
    import cadquery as cq
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.IGESControl import IGESControl_Reader

    reader = IGESControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise DomainExecutionError("drawing_model", "IGES reader rejected the drawing model")
    reader.TransferRoots()
    return cq.Shape(reader.OneShape())


def _sheet(value: Any) -> dict[str, Any]:
    item = require_mapping(value, path="arguments.plan.sheet")
    require_closed(
        item,
        required={"orientation", "standard"},
        optional={"height", "width"},
        path="arguments.plan.sheet",
    )
    standard = require_enum(
        item["standard"], set(_SHEETS) | {"custom"}, path="arguments.plan.sheet.standard"
    )
    orientation = require_enum(
        item["orientation"], {"landscape", "portrait"}, path="arguments.plan.sheet.orientation"
    )
    if standard == "custom":
        width = _positive(item.get("width"), "arguments.plan.sheet.width")
        height = _positive(item.get("height"), "arguments.plan.sheet.height")
    else:
        if "width" in item or "height" in item:
            raise DomainExecutionError("sheet_size", "standard sheets cannot override dimensions")
        width, height = _SHEETS[standard]
    if orientation == "landscape" and height > width:
        width, height = height, width
    elif orientation == "portrait" and width > height:
        width, height = height, width
    if not 50 <= width <= 2_000 or not 50 <= height <= 2_000:
        raise DomainExecutionError("sheet_size", "sheet size is outside admitted bounds")
    return {
        "height_mm": height,
        "orientation": orientation,
        "standard": standard,
        "width_mm": width,
    }


def _title_block(value: Any) -> dict[str, str]:
    item = require_mapping(value, path="arguments.plan.title_block")
    require_closed(
        item,
        required={"author", "date", "drawing_number", "revision", "title"},
        optional={"approval", "organization"},
        path="arguments.plan.title_block",
    )
    result = {
        key: _text(item[key], f"arguments.plan.title_block.{key}", 256)
        for key in sorted({"author", "date", "drawing_number", "revision", "title"})
    }
    result["approval"] = (
        _optional_text(item.get("approval"), "arguments.plan.title_block.approval", 256) or ""
    )
    result["organization"] = (
        _optional_text(item.get("organization"), "arguments.plan.title_block.organization", 256)
        or ""
    )
    return result


def _views(
    value: Any,
    *,
    shape: Any,
    sheet: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, str], list[dict[str, Any]]]:
    from cadquery.occ_impl.exporters.svg import getSVG

    items = _sequence(value, "arguments.plan.views", 32)
    if not items:
        raise DomainExecutionError("drawing_views", "drawing requires at least one view")
    views: list[dict[str, Any]] = []
    rendered: dict[str, str] = {}
    evidence: list[dict[str, Any]] = []
    known: set[str] = set()
    for index, source in enumerate(items):
        path = f"arguments.plan.views[{index}]"
        item = require_mapping(source, path=path)
        require_closed(
            item,
            required={"id", "origin", "size", "type"},
            optional={
                "break_gap",
                "detail_center",
                "detail_radius",
                "direction",
                "label",
                "scale",
                "section_plane",
                "show_hidden",
                "source_view",
            },
            path=path,
        )
        identifier = require_id(item["id"], path=f"{path}.id")
        if identifier in known:
            raise DomainExecutionError("duplicate_view", f"duplicate view {identifier!r}")
        view_type = require_enum(item["type"], _VIEW_TYPES, path=f"{path}.type")
        source_view = item.get("source_view")
        if source_view is not None:
            source_view = require_id(source_view, path=f"{path}.source_view")
            if source_view not in known:
                raise DomainExecutionError("source_view", "source view must precede its derivative")
        origin = list(
            require_vector(item["origin"], path=f"{path}.origin", size=2, minimum=0, maximum=2_000)
        )
        size = list(
            require_vector(item["size"], path=f"{path}.size", size=2, minimum=1, maximum=2_000)
        )
        if origin[0] + size[0] > sheet["width_mm"] or origin[1] + size[1] > sheet["height_mm"]:
            raise DomainExecutionError("view_sheet", f"{identifier} extends outside the sheet")
        direction = tuple(
            require_vector(
                item.get("direction", _default_direction(view_type)),
                path=f"{path}.direction",
                size=3,
            )
        )
        if math.sqrt(sum(component * component for component in direction)) <= 1e-12:
            raise DomainExecutionError("view_direction", "view direction cannot be zero")
        render_shape = shape
        section_plane = None
        if view_type == "section":
            section_plane = require_mapping(item.get("section_plane"), path=f"{path}.section_plane")
            require_closed(
                section_plane, required={"normal", "origin"}, path=f"{path}.section_plane"
            )
            plane_origin = require_vector(
                section_plane["origin"], path=f"{path}.section_plane.origin", size=3
            )
            plane_normal = require_vector(
                section_plane["normal"], path=f"{path}.section_plane.normal", size=3
            )
            if math.sqrt(sum(component * component for component in plane_normal)) <= 1e-12:
                raise DomainExecutionError("section_plane", "section normal cannot be zero")
            import cadquery as cq

            bounds = shape.BoundingBox()
            span = max(bounds.xlen, bounds.ylen, bounds.zlen) * 4.0
            plane = cq.Face.makePlane(
                span,
                span,
                cq.Vector(*plane_origin),
                cq.Vector(*plane_normal),
            )
            render_shape = shape.intersect(plane)
            if not render_shape.Edges():
                raise DomainExecutionError(
                    "section_empty", "section plane does not cross the model"
                )
            direction = tuple(plane_normal)
        explicit_scale = item.get("scale", "auto")
        if explicit_scale != "auto":
            explicit_scale = require_number(
                explicit_scale, path=f"{path}.scale", minimum=0, maximum=1000, strict_minimum=True
            )
        fit_scale = _fit_scale(shape, size)
        effective_scale = fit_scale if explicit_scale == "auto" else float(explicit_scale)
        if explicit_scale != "auto" and effective_scale > fit_scale * 1.001:
            raise DomainExecutionError(
                "view_scale", f"{identifier} does not fit its declared viewport"
            )
        width_px = max(100, round(size[0] * 3.0))
        height_px = max(100, round(size[1] * 3.0))
        fragment = getSVG(
            render_shape,
            {
                "height": height_px,
                "marginLeft": 8,
                "marginTop": 8,
                "projectionDir": direction,
                "showAxes": False,
                "showHidden": bool(item.get("show_hidden", True)),
                "width": width_px,
            },
        )
        nested = ET.fromstring(fragment)
        nested.set("data-view", identifier)
        nested.set("data-view-id", identifier)
        nested.set("height", str(size[1]))
        nested.set("width", str(size[0]))
        nested.set("x", str(origin[0]))
        nested.set("y", str(origin[1]))
        rendered[identifier] = ET.tostring(nested, encoding="unicode")
        record = {
            "break_gap_mm": require_number(
                item.get("break_gap", 0), path=f"{path}.break_gap", minimum=0
            ),
            "detail_center": list(
                require_vector(
                    item.get("detail_center", [0, 0]), path=f"{path}.detail_center", size=2
                )
            ),
            "detail_radius_mm": require_number(
                item.get("detail_radius", 0), path=f"{path}.detail_radius", minimum=0
            ),
            "direction": list(direction),
            "effective_scale": effective_scale,
            "id": identifier,
            "label": _text(item.get("label", identifier), f"{path}.label", 128),
            "origin_mm": origin,
            "section_plane": section_plane,
            "show_hidden": bool(item.get("show_hidden", True)),
            "size_mm": size,
            "source_view": source_view,
            "type": view_type,
        }
        views.append(record)
        evidence.append(
            {
                "effective_scale": effective_scale,
                "fit_scale": fit_scale,
                "hidden_line_projection": "occt-hlr",
                "id": identifier,
                "section_edge_count": len(render_shape.Edges()) if view_type == "section" else None,
                "type": view_type,
                "vector_path_count": fragment.count("<path"),
            }
        )
        known.add(identifier)
    return views, rendered, evidence


def _dimensions(value: Any, *, sheet: Mapping[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, source in enumerate(_sequence(value, "arguments.plan.dimensions", 256)):
        path = f"arguments.plan.dimensions[{index}]"
        item = require_mapping(source, path=path)
        require_closed(
            item,
            required={"id", "points", "type", "value"},
            optional={"datum", "prefix", "suffix", "text", "tolerance", "unit"},
            path=path,
        )
        identifier = require_id(item["id"], path=f"{path}.id")
        if identifier in seen:
            raise DomainExecutionError("duplicate_dimension", f"duplicate dimension {identifier!r}")
        seen.add(identifier)
        points = [
            list(
                require_vector(
                    point, path=f"{path}.points[{point_index}]", size=2, minimum=0, maximum=2_000
                )
            )
            for point_index, point in enumerate(_sequence(item["points"], f"{path}.points", 8))
        ]
        if not points or any(
            point[0] > sheet["width_mm"] or point[1] > sheet["height_mm"] for point in points
        ):
            raise DomainExecutionError("dimension_points", "dimension points must lie on the sheet")
        tolerance = require_mapping(item.get("tolerance", {}), path=f"{path}.tolerance")
        require_closed(
            tolerance, required=set(), optional={"lower", "upper"}, path=f"{path}.tolerance"
        )
        result.append(
            {
                "datum": _optional_text(item.get("datum"), f"{path}.datum", 64),
                "id": identifier,
                "points_mm": points,
                "prefix": _optional_text(item.get("prefix"), f"{path}.prefix", 32),
                "suffix": _optional_text(item.get("suffix"), f"{path}.suffix", 32),
                "text": _optional_text(item.get("text"), f"{path}.text", 128),
                "tolerance": {
                    "lower": require_number(
                        tolerance.get("lower", 0), path=f"{path}.tolerance.lower"
                    ),
                    "upper": require_number(
                        tolerance.get("upper", 0), path=f"{path}.tolerance.upper"
                    ),
                },
                "type": require_enum(item["type"], _DIMENSION_TYPES, path=f"{path}.type"),
                "unit": require_enum(
                    item.get("unit", "mm"), {"deg", "inch", "mm"}, path=f"{path}.unit"
                ),
                "value": require_number(item["value"], path=f"{path}.value"),
            }
        )
    return result


def _annotations(value: Any, *, views: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    known_views = {item["id"] for item in views}
    result: list[dict[str, Any]] = []
    for index, source in enumerate(_sequence(value, "arguments.plan.annotations", 256)):
        path = f"arguments.plan.annotations[{index}]"
        item = require_mapping(source, path=path)
        require_closed(
            item,
            required={"id", "position", "text", "type", "view_id"},
            optional={"datum_refs", "feature_ref", "standard", "symbol"},
            path=path,
        )
        view_id = require_id(item["view_id"], path=f"{path}.view_id")
        if view_id not in known_views:
            raise DomainExecutionError("annotation_view", "annotation view is missing")
        datum_refs = _sequence(item.get("datum_refs", []), f"{path}.datum_refs", 8)
        result.append(
            {
                "datum_refs": [_text(value, f"{path}.datum_refs", 32) for value in datum_refs],
                "feature_ref": _optional_text(item.get("feature_ref"), f"{path}.feature_ref", 128),
                "id": require_id(item["id"], path=f"{path}.id"),
                "position_mm": list(
                    require_vector(
                        item["position"], path=f"{path}.position", size=2, minimum=0, maximum=2_000
                    )
                ),
                "standard": _optional_text(item.get("standard"), f"{path}.standard", 64),
                "symbol": _optional_text(item.get("symbol"), f"{path}.symbol", 64),
                "text": _text(item["text"], f"{path}.text", 512),
                "type": require_enum(item["type"], _ANNOTATION_TYPES, path=f"{path}.type"),
                "view_id": view_id,
            }
        )
    if len({item["id"] for item in result}) != len(result):
        raise DomainExecutionError("duplicate_annotation", "annotation IDs must be unique")
    return result


def _revisions(value: Any) -> list[dict[str, str]]:
    result = []
    for index, source in enumerate(_sequence(value, "arguments.plan.revision_table", 64)):
        path = f"arguments.plan.revision_table[{index}]"
        item = require_mapping(source, path=path)
        require_closed(item, required={"author", "date", "description", "revision"}, path=path)
        result.append({key: _text(item[key], f"{path}.{key}", 256) for key in sorted(item)})
    return result


def _svg(state: Mapping[str, Any], view_svgs: Mapping[str, str]) -> str:
    sheet = state["sheet"]
    width, height = sheet["width_mm"], sheet["height_mm"]
    pieces = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}mm" height="{height}mm" viewBox="0 0 {width} {height}" data-model-sha256="{state["model"]["sha256"]}">',
        '<g id="sheet" fill="none" stroke="#111" stroke-width="0.35">',
        f'<rect x="5" y="5" width="{width - 10}" height="{height - 10}"/>',
        "</g>",
    ]
    pieces.extend(view_svgs[item["id"]] for item in state["views"])
    pieces.append('<g id="view-labels" font-family="sans-serif" font-size="3.5">')
    for view in state["views"]:
        pieces.append(
            f'<text data-view-type="{view["type"]}" x="{view["origin_mm"][0]}" y="{view["origin_mm"][1] + view["size_mm"][1] + 4}">{html.escape(view["label"])}</text>'
        )
        if view["type"] == "break":
            x = view["origin_mm"][0] + view["size_mm"][0] / 2
            y = view["origin_mm"][1] + view["size_mm"][1] / 2
            pieces.append(
                f'<path data-break-view="{view["id"]}" d="M{x - 3},{y - 4} l2,3 l-2,3 l2,3 M{x + 3},{y - 4} l-2,3 l2,3 l-2,3" fill="none" stroke="#111"/>'
            )
    pieces.append("</g>")
    pieces.append(
        '<g id="dimensions" font-family="sans-serif" font-size="3.2" stroke="#135" fill="#135">'
    )
    for dimension in state["dimensions"]:
        points = dimension["points_mm"]
        if len(points) >= 2:
            pieces.append(
                f'<line data-dimension-id="{dimension["id"]}" data-model-value="{dimension["value"]}" data-units="{dimension["unit"]}" x1="{points[0][0]}" y1="{points[0][1]}" x2="{points[1][0]}" y2="{points[1][1]}"/>'
            )
        point = points[0]
        pieces.append(
            f'<text x="{point[0]}" y="{point[1] - 2}">{html.escape(_dimension_text(dimension))}</text>'
        )
    pieces.append("</g>")
    pieces.append('<g id="annotations" font-family="sans-serif" font-size="3.2">')
    for annotation in state["annotations"]:
        pieces.append(
            f'<text data-annotation-id="{annotation["id"]}" data-annotation-type="{annotation["type"]}" x="{annotation["position_mm"][0]}" y="{annotation["position_mm"][1]}">{html.escape(annotation["text"])}</text>'
        )
    pieces.append("</g>")
    title = state["title_block"]
    pieces.extend(
        [
            f'<g id="title-block" font-family="sans-serif" font-size="3"><rect x="{width - 85}" y="{height - 35}" width="80" height="30" fill="none" stroke="#111"/>',
            f'<text x="{width - 82}" y="{height - 28}">{html.escape(title["title"])}</text>',
            f'<text x="{width - 82}" y="{height - 22}">DWG {html.escape(title["drawing_number"])}</text>',
            f'<text x="{width - 82}" y="{height - 16}">REV {html.escape(title["revision"])}</text>',
            f'<text x="{width - 82}" y="{height - 10}">{html.escape(title["author"])} {html.escape(title["date"])}</text></g>',
        ]
    )
    pieces.append("</svg>")
    value = "\n".join(pieces)
    try:
        ET.fromstring(value)
    except ET.ParseError as exc:
        raise DomainExecutionError("drawing_svg", "generated SVG is malformed") from exc
    return value


def _write_dxf(path: Path, state: Mapping[str, Any]) -> dict[str, Any]:
    import ezdxf

    doc = ezdxf.new("R2013", setup=True)
    doc.units = 4
    if "LATTICE" not in doc.appids:
        doc.appids.add("LATTICE")
    for layer, color in (
        ("VISIBLE", 7),
        ("HIDDEN", 8),
        ("DIMENSIONS", 5),
        ("GDT", 3),
        ("CENTER", 4),
        ("TITLE", 2),
    ):
        if layer not in doc.layers:
            doc.layers.add(layer, color=color)
    msp = doc.modelspace()
    width, height = state["sheet"]["width_mm"], state["sheet"]["height_mm"]
    msp.add_lwpolyline(
        [(5, 5), (width - 5, 5), (width - 5, height - 5), (5, height - 5)],
        close=True,
        dxfattribs={"layer": "VISIBLE"},
    )
    for view in state["views"]:
        x, y = view["origin_mm"]
        w, h = view["size_mm"]
        msp.add_lwpolyline(
            [(x, y), (x + w, y), (x + w, y + h), (x, y + h)],
            close=True,
            dxfattribs={"layer": "VISIBLE"},
        )
        msp.add_text(view["label"], height=3, dxfattribs={"layer": "TITLE"}).set_placement(
            (x, y + h + 2)
        )
    for dimension in state["dimensions"]:
        points = dimension["points_mm"]
        if dimension["type"] == "linear" and len(points) >= 2:
            try:
                msp.add_aligned_dim(
                    points[0],
                    points[1],
                    5,
                    text=_dimension_text(dimension),
                    dxfattribs={"layer": "DIMENSIONS"},
                ).render()
                continue
            except (TypeError, ValueError):
                pass
        x, y = points[0]
        msp.add_text(
            _dimension_text(dimension), height=2.5, dxfattribs={"layer": "DIMENSIONS"}
        ).set_placement((x, y))
    for annotation in state["annotations"]:
        layer = "GDT" if annotation["type"] in {"datum", "gdt", "surface_finish"} else "CENTER"
        msp.add_mtext(
            annotation["text"], dxfattribs={"layer": layer, "char_height": 2.5}
        ).set_location(tuple(annotation["position_mm"]))
    title = state["title_block"]
    title_entity = msp.add_mtext(
        f"{title['title']}\\PDWG {title['drawing_number']} REV {title['revision']}",
        dxfattribs={"layer": "TITLE", "char_height": 2.5},
    )
    title_entity.set_location((width - 80, height - 30))
    title_entity.set_xdata("LATTICE", [(1000, state["model"]["sha256"])])
    doc.saveas(path)
    checked = ezdxf.readfile(path)
    auditor = checked.audit()
    if auditor.has_errors:
        raise DomainExecutionError("drawing_dxf", "DXF audit reported structural errors")
    counts: dict[str, int] = {}
    for entity in checked.modelspace():
        counts[entity.dxftype()] = counts.get(entity.dxftype(), 0) + 1
    return {
        "entity_counts": dict(sorted(counts.items())),
        "layer_count": len(checked.layers),
        "status": "passed",
    }


def _pdf(state: Mapping[str, Any]) -> bytes:
    width_pt = state["sheet"]["width_mm"] * 72.0 / 25.4
    height_pt = state["sheet"]["height_mm"] * 72.0 / 25.4
    commands = ["0.5 w", f"14 14 {width_pt - 28:.3f} {height_pt - 28:.3f} re S"]
    lines = [
        state["title_block"]["title"],
        f"DWG {state['title_block']['drawing_number']} REV {state['title_block']['revision']}",
        f"MODEL SHA256 {state['model']['sha256']}",
        *[
            f"VIEW {item['id']} {item['type']} SCALE {item['effective_scale']:.6g}"
            for item in state["views"]
        ],
        *[f"DIM {item['id']} {_dimension_text(item)}" for item in state["dimensions"]],
        *[f"ANNOTATION {item['type']} {item['text']}" for item in state["annotations"]],
        *[f"REVISION {item['revision']} {item['description']}" for item in state["revision_table"]],
    ]
    y = height_pt - 28
    for line in lines:
        commands.append(f"BT /F1 8 Tf 24 {y:.3f} Td ({_pdf_escape(line)}) Tj ET")
        y -= 11
        if y < 22:
            break
    stream = ("\n".join(commands) + "\n").encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width_pt:.3f} {height_pt:.3f}] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"endstream",
        f"<< /Title ({_pdf_escape(state['title_block']['title'])}) /Subject (model-sha256:{state['model']['sha256']}) /Producer (Lattice CAD domain v1) >>".encode(
            "latin-1", "replace"
        ),
    ]
    result = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(len(result))
        result.extend(f"{index} 0 obj\n".encode())
        result.extend(body)
        result.extend(b"\nendobj\n")
    xref = len(result)
    result.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    result.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        result.extend(f"{offset:010d} 00000 n \n".encode())
    result.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 6 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(result)


def _validate_pdf(path: Path) -> None:
    content = path.read_bytes()
    if (
        not content.startswith(b"%PDF-1.4")
        or b"xref\n" not in content
        or not content.rstrip().endswith(b"%%EOF")
    ):
        raise DomainExecutionError("drawing_pdf", "generated PDF structure is invalid")


def _fit_scale(shape: Any, size: Sequence[float]) -> float:
    box = shape.BoundingBox()
    span = max(box.xlen, box.ylen, box.zlen, 1e-9)
    return 0.75 * min(float(size[0]), float(size[1])) / span


def _default_direction(view_type: str) -> list[float]:
    if view_type == "isometric":
        return [-1.75, 1.1, 5.0]
    if view_type in {"projected", "aligned"}:
        return [1.0, 0.0, 0.0]
    return [0.0, 0.0, 1.0]


def _dimension_text(item: Mapping[str, Any]) -> str:
    if item.get("text"):
        return str(item["text"])
    prefix = item.get("prefix") or ""
    suffix = item.get("suffix") or ""
    tolerance = item["tolerance"]
    tol = (
        ""
        if tolerance["lower"] == tolerance["upper"] == 0
        else f" +{tolerance['upper']}/-{abs(tolerance['lower'])}"
    )
    return f"{prefix}{item['value']:g} {item['unit']}{tol}{suffix}"


def _exports(value: Any) -> list[str]:
    exports = _sequence(value, "arguments.plan.exports", 8)
    if any(item not in {"dxf", "pdf", "svg"} for item in exports) or len(set(exports)) != len(
        exports
    ):
        raise DomainExecutionError("drawing_exports", "drawing exports are invalid")
    if not exports:
        raise DomainExecutionError("drawing_exports", "at least one drawing export is required")
    return sorted(exports)


def _counts(items: Sequence[Mapping[str, Any]], key: str) -> dict[str, int]:
    result: dict[str, int] = {}
    for item in items:
        value = str(item[key])
        result[value] = result.get(value, 0) + 1
    return dict(sorted(result.items()))


def _sequence(value: Any, path: str, maximum: int) -> list[Any]:
    if not isinstance(value, list) or len(value) > maximum:
        raise DomainExecutionError("invalid_array", f"{path} must be a bounded array", path=path)
    return value


def _positive(value: Any, path: str) -> float:
    return require_number(value, path=path, minimum=0, strict_minimum=True)


def _text(value: Any, path: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise DomainExecutionError("drawing_text", f"{path} must be bounded text", path=path)
    return value.strip()


def _optional_text(value: Any, path: str, maximum: int) -> str | None:
    return None if value is None else _text(value, path, maximum)


def _pdf_escape(value: Any) -> str:
    return (
        str(value)
        .encode("latin-1", "replace")
        .decode("latin-1")
        .replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
    )
