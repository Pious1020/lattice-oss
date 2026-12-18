"""Independent parsers for neutral CAD, drawings, analysis, and packages."""

from __future__ import annotations

import io
import math
import os
import re
import stat
import struct
import sys
import tempfile
import zipfile
from collections import Counter
from contextlib import contextmanager
from pathlib import PurePosixPath
from typing import Any, Callable
from xml.etree import ElementTree

import ezdxf
from ezdxf import bbox as ezdxf_bbox
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.Bnd import Bnd_Box
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.IGESControl import IGESControl_Reader
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from pypdf import PdfReader

from .protocol import ScorerError, sha256_bytes, strict_json_loads

Parser = Callable[[bytes, str], Any]
MAX_ARCHIVE_MEMBERS = 512
MAX_ARCHIVE_UNCOMPRESSED = 64 * 1024 * 1024
MAX_XML_BYTES = 32 * 1024 * 1024


def parse_step(data: bytes, name: str) -> dict[str, Any]:
    return _parse_brep(data, name, STEPControl_Reader)


def parse_iges(data: bytes, name: str) -> dict[str, Any]:
    return _parse_brep(data, name, IGESControl_Reader)


def _parse_brep(data: bytes, name: str, reader_type: type) -> dict[str, Any]:
    suffix = ".step" if reader_type is STEPControl_Reader else ".iges"
    try:
        with _silence_native_output(), tempfile.NamedTemporaryFile(suffix=suffix) as handle:
            handle.write(data)
            handle.flush()
            reader = reader_type()
            if reader.ReadFile(handle.name) != IFSelect_RetDone:
                raise ScorerError("invalid_geometry", f"{name!r} could not be read")
            transferred = reader.TransferRoots()
            if transferred <= 0:
                raise ScorerError("invalid_geometry", f"{name!r} has no transferable roots")
            shape = reader.OneShape()
    except ScorerError:
        raise
    except Exception as exc:
        raise ScorerError("invalid_geometry", f"{name!r} neutral geometry parse failed") from exc
    if shape.IsNull():
        raise ScorerError("invalid_geometry", f"{name!r} contains a null shape")
    try:
        counts = {
            "solids": _count_subshapes(shape, TopAbs_SOLID),
            "shells": _count_subshapes(shape, TopAbs_SHELL),
            "faces": _count_subshapes(shape, TopAbs_FACE),
            "edges": _count_subshapes(shape, TopAbs_EDGE),
        }
        box = Bnd_Box()
        BRepBndLib.Add_s(shape, box)
        if box.IsVoid():
            raise ScorerError("invalid_geometry", f"{name!r} has no finite bounding box")
        xmin, ymin, zmin, xmax, ymax, zmax = box.Get()
        volume_props = GProp_GProps()
        surface_props = GProp_GProps()
        BRepGProp.VolumeProperties_s(shape, volume_props)
        BRepGProp.SurfaceProperties_s(shape, surface_props)
        solid_shapes = _subshapes(shape, TopAbs_SOLID)
        solid_details = [_solid_detail(item) for item in solid_shapes]
        minimum_clearance, maximum_interference = _solid_pair_evidence(solid_shapes)
        result = {
            "valid": bool(BRepCheck_Analyzer(shape).IsValid()),
            "counts": counts,
            "bbox": {
                "min": [xmin, ymin, zmin],
                "max": [xmax, ymax, zmax],
                "size": [xmax - xmin, ymax - ymin, zmax - zmin],
            },
            "volume_mm3": abs(float(volume_props.Mass())),
            "area_mm2": abs(float(surface_props.Mass())),
            "solid_details": solid_details,
            "minimum_solid_clearance_mm": minimum_clearance,
            "maximum_pair_interference_mm3": maximum_interference,
        }
    except ScorerError:
        raise
    except Exception as exc:
        raise ScorerError("invalid_geometry", f"{name!r} shape interrogation failed") from exc
    if not all(math.isfinite(item) for item in (*result["bbox"]["size"], result["volume_mm3"])):
        raise ScorerError("invalid_geometry", f"{name!r} produced non-finite measurements")
    return result


def _count_subshapes(shape: Any, kind: Any) -> int:
    explorer = TopExp_Explorer(shape, kind)
    count = 0
    while explorer.More():
        # Touch the object so a malformed topology cannot be counted without traversal.
        explorer.Current()
        count += 1
        explorer.Next()
    return count


def _subshapes(shape: Any, kind: Any) -> list[Any]:
    explorer = TopExp_Explorer(shape, kind)
    result: list[Any] = []
    while explorer.More():
        result.append(explorer.Current())
        explorer.Next()
    return result


def _solid_detail(shape: Any) -> dict[str, Any]:
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box)
    if box.IsVoid():
        raise ScorerError("invalid_geometry", "solid has no finite bounding box")
    xmin, ymin, zmin, xmax, ymax, zmax = box.Get()
    properties = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, properties)
    center = properties.CentreOfMass()
    return {
        "bbox": {
            "min": [xmin, ymin, zmin],
            "max": [xmax, ymax, zmax],
            "size": [xmax - xmin, ymax - ymin, zmax - zmin],
        },
        "center_of_mass_mm": [float(center.X()), float(center.Y()), float(center.Z())],
        "valid": bool(BRepCheck_Analyzer(shape).IsValid()),
        "volume_mm3": abs(float(properties.Mass())),
    }


def _solid_pair_evidence(shapes: list[Any]) -> tuple[float | None, float]:
    if len(shapes) < 2:
        return None, 0.0
    minimum = math.inf
    maximum_interference = 0.0
    for first_index, first in enumerate(shapes):
        for second in shapes[first_index + 1 :]:
            distance = BRepExtrema_DistShapeShape(first, second)
            distance.Perform()
            if not distance.IsDone():
                raise ScorerError("invalid_geometry", "solid-pair distance query failed")
            minimum = min(minimum, max(0.0, float(distance.Value())))
            common = BRepAlgoAPI_Common(first, second)
            common.Build()
            if not common.IsDone():
                raise ScorerError("invalid_geometry", "solid-pair intersection query failed")
            properties = GProp_GProps()
            BRepGProp.VolumeProperties_s(common.Shape(), properties)
            maximum_interference = max(maximum_interference, abs(float(properties.Mass())))
    return minimum, maximum_interference


@contextmanager
def _silence_native_output():
    """Keep native reader chatter off the scorer's process protocol streams."""

    sys.stdout.flush()
    sys.stderr.flush()
    saved_stdout = os.dup(1)
    saved_stderr = os.dup(2)
    null_fd = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(null_fd, 1)
        os.dup2(null_fd, 2)
        yield
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os.dup2(saved_stdout, 1)
        os.dup2(saved_stderr, 2)
        os.close(saved_stdout)
        os.close(saved_stderr)
        os.close(null_fd)


def parse_stl(data: bytes, name: str) -> dict[str, Any]:
    del name
    triangles: list[tuple[tuple[float, float, float], ...]] = []
    if len(data) >= 84:
        count = struct.unpack_from("<I", data, 80)[0]
        if count > 0 and len(data) == 84 + count * 50:
            for index in range(count):
                offset = 84 + index * 50 + 12
                values = struct.unpack_from("<9f", data, offset)
                triangles.append(tuple(tuple(values[pos : pos + 3]) for pos in (0, 3, 6)))
    if not triangles:
        try:
            text = data.decode("ascii")
        except UnicodeDecodeError as exc:
            raise ScorerError("invalid_stl", "STL is neither bounded binary nor ASCII") from exc
        vertices = [
            tuple(float(value) for value in match.groups())
            for match in re.finditer(
                r"(?im)^\s*vertex\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s*$",
                text,
            )
        ]
        if not vertices or len(vertices) % 3:
            raise ScorerError("invalid_stl", "ASCII STL has incomplete triangle vertices")
        triangles = [tuple(vertices[index : index + 3]) for index in range(0, len(vertices), 3)]
    vertices_flat = [vertex for triangle in triangles for vertex in triangle]
    if not all(math.isfinite(value) for vertex in vertices_flat for value in vertex):
        raise ScorerError("invalid_stl", "STL contains non-finite coordinates")
    edge_counts: Counter[tuple[tuple[float, ...], tuple[float, ...]]] = Counter()
    area = 0.0
    signed_volume = 0.0
    for a, b, c in triangles:
        ab = _subtract(b, a)
        ac = _subtract(c, a)
        cross = _cross(ab, ac)
        area += 0.5 * _norm(cross)
        signed_volume += _dot(a, _cross(b, c)) / 6.0
        quantized = [tuple(round(value, 9) for value in vertex) for vertex in (a, b, c)]
        for first, second in ((quantized[0], quantized[1]), (quantized[1], quantized[2]), (quantized[2], quantized[0])):
            edge_counts[tuple(sorted((first, second)))] += 1
    minima = [min(vertex[axis] for vertex in vertices_flat) for axis in range(3)]
    maxima = [max(vertex[axis] for vertex in vertices_flat) for axis in range(3)]
    return {
        "triangle_count": len(triangles),
        "bbox": {
            "min": minima,
            "max": maxima,
            "size": [maximum - minimum for minimum, maximum in zip(minima, maxima, strict=True)],
        },
        "surface_area_mm2": area,
        "signed_volume_mm3": signed_volume,
        "volume_mm3": abs(signed_volume),
        "watertight": bool(edge_counts) and all(count == 2 for count in edge_counts.values()),
        "boundary_edge_count": sum(count != 2 for count in edge_counts.values()),
    }


def parse_3mf(data: bytes, name: str) -> dict[str, Any]:
    members = _read_zip(data, name)
    model_names = sorted(path for path in members if path.lower().endswith(".model"))
    if len(model_names) != 1:
        raise ScorerError("invalid_3mf", "3MF must contain exactly one model part")
    model_data = members[model_names[0]]
    root = _parse_xml(model_data, source="3MF model")
    if _local_name(root.tag) != "model":
        raise ScorerError("invalid_3mf", "3MF model root is invalid")
    unit = root.attrib.get("unit", "millimeter")
    scale = {
        "micron": 0.001,
        "millimeter": 1.0,
        "centimeter": 10.0,
        "inch": 25.4,
        "foot": 304.8,
        "meter": 1000.0,
    }.get(unit)
    if scale is None:
        raise ScorerError("invalid_3mf", f"unsupported 3MF unit {unit!r}")
    meshes_by_id: dict[
        str, tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]
    ] = {}
    components_by_id: dict[str, list[str]] = {}
    object_ids: set[str] = set()
    for element in root.iter():
        if _local_name(element.tag) != "object":
            continue
        object_id = element.attrib.get("id")
        if not object_id or object_id in object_ids:
            raise ScorerError("invalid_3mf", "3MF object IDs must be present and unique")
        object_ids.add(object_id)
        meshes = [child for child in element if _local_name(child.tag) == "mesh"]
        component_groups = [
            child for child in element if _local_name(child.tag) == "components"
        ]
        if len(meshes) + len(component_groups) != 1:
            raise ScorerError("invalid_3mf", "3MF object must contain one mesh or component group")
        if component_groups:
            references: list[str] = []
            for component in component_groups[0]:
                if _local_name(component.tag) != "component":
                    continue
                if "transform" in component.attrib:
                    raise ScorerError(
                        "invalid_3mf", "transformed 3MF components are not accepted"
                    )
                reference = component.attrib.get("objectid")
                if not reference:
                    raise ScorerError("invalid_3mf", "3MF component reference is missing")
                references.append(reference)
            if not references:
                raise ScorerError("invalid_3mf", "3MF component group is empty")
            components_by_id[object_id] = references
            continue
        mesh = meshes[0]
        vertex_groups = [child for child in mesh if _local_name(child.tag) == "vertices"]
        triangle_groups = [child for child in mesh if _local_name(child.tag) == "triangles"]
        if len(vertex_groups) != 1 or len(triangle_groups) != 1:
            raise ScorerError("invalid_3mf", "3MF mesh structure is invalid")
        object_vertices: list[tuple[float, float, float]] = []
        for vertex_element in vertex_groups[0]:
            if _local_name(vertex_element.tag) != "vertex":
                continue
            try:
                vertex = tuple(
                    float(vertex_element.attrib[axis]) * scale for axis in ("x", "y", "z")
                )
            except (KeyError, ValueError) as exc:
                raise ScorerError("invalid_3mf", "3MF contains an invalid vertex") from exc
            if not all(math.isfinite(value) for value in vertex):
                raise ScorerError("invalid_3mf", "3MF contains a non-finite vertex")
            object_vertices.append(vertex)
        object_triangles: list[tuple[int, int, int]] = []
        for triangle_element in triangle_groups[0]:
            if _local_name(triangle_element.tag) != "triangle":
                continue
            try:
                triangle = tuple(int(triangle_element.attrib[key]) for key in ("v1", "v2", "v3"))
            except (KeyError, ValueError) as exc:
                raise ScorerError("invalid_3mf", "3MF contains an invalid triangle") from exc
            if len(set(triangle)) != 3 or any(
                index < 0 or index >= len(object_vertices) for index in triangle
            ):
                raise ScorerError("invalid_3mf", "3MF triangle indices are invalid")
            object_triangles.append(triangle)
        if not object_vertices or not object_triangles:
            raise ScorerError("invalid_3mf", "3MF mesh must contain vertices and triangles")
        meshes_by_id[object_id] = (object_vertices, object_triangles)

    def resolve_object(
        object_id: str, *, ancestry: tuple[str, ...] = ()
    ) -> tuple[list[tuple[float, float, float]], int]:
        if object_id in ancestry or len(ancestry) > 64:
            raise ScorerError("invalid_3mf", "3MF component graph is cyclic or too deep")
        mesh = meshes_by_id.get(object_id)
        if mesh is not None:
            object_vertices, object_triangles = mesh
            used_indices = {index for triangle in object_triangles for index in triangle}
            return [object_vertices[index] for index in sorted(used_indices)], len(
                object_triangles
            )
        references = components_by_id.get(object_id)
        if references is None:
            raise ScorerError("invalid_3mf", "3MF references a missing object")
        vertices: list[tuple[float, float, float]] = []
        triangles = 0
        for reference in references:
            child_vertices, child_triangles = resolve_object(
                reference, ancestry=(*ancestry, object_id)
            )
            vertices.extend(child_vertices)
            triangles += child_triangles
        return vertices, triangles

    build_items = [item for item in root.iter() if _local_name(item.tag) == "item"]
    if not build_items:
        raise ScorerError("invalid_3mf", "3MF build must contain at least one item")
    built_vertices: list[tuple[float, float, float]] = []
    triangle_count = 0
    for item in build_items:
        if "transform" in item.attrib:
            raise ScorerError("invalid_3mf", "transformed 3MF build items are not accepted")
        object_id = item.attrib.get("objectid")
        if not object_id:
            raise ScorerError("invalid_3mf", "3MF build item has no object reference")
        object_vertices, object_triangles = resolve_object(object_id)
        built_vertices.extend(object_vertices)
        triangle_count += object_triangles
    minima = [min(vertex[axis] for vertex in built_vertices) for axis in range(3)]
    maxima = [max(vertex[axis] for vertex in built_vertices) for axis in range(3)]
    return {
        "unit": unit,
        "vertex_count": len(built_vertices),
        "triangle_count": triangle_count,
        "build_item_count": len(build_items),
        "bbox": {
            "min": minima,
            "max": maxima,
            "size": [maximum - minimum for minimum, maximum in zip(minima, maxima, strict=True)],
        },
    }


def parse_dxf(data: bytes, name: str) -> dict[str, Any]:
    try:
        document = ezdxf.read(io.StringIO(data.decode("utf-8")))
        entities = list(document.modelspace())
    except Exception as exc:
        raise ScorerError("invalid_dxf", f"{name!r} is not a readable DXF") from exc
    types = Counter(entity.dxftype() for entity in entities)
    layers = Counter(str(entity.dxf.layer) for entity in entities)
    texts: list[str] = []
    for entity in entities:
        if entity.dxftype() == "TEXT":
            texts.append(str(entity.dxf.text))
        elif entity.dxftype() == "MTEXT":
            texts.append(str(entity.text))
    extents = ezdxf_bbox.extents(entities)
    bounding_box = None
    if extents.has_data:
        bounding_box = {
            "min": list(extents.extmin),
            "max": list(extents.extmax),
            "size": list(extents.size),
        }
    return {
        "entity_count": len(entities),
        "entity_types": dict(sorted(types.items())),
        "layers": dict(sorted(layers.items())),
        "block_names": sorted(name for name in document.blocks.block_names() if not name.startswith("*")),
        "dimension_count": types["DIMENSION"],
        "hatch_count": types["HATCH"],
        "texts": texts[:1000],
        "bbox": bounding_box,
        "insertion_units_code": int(document.header.get("$INSUNITS", 0)),
    }


def parse_svg(data: bytes, name: str) -> dict[str, Any]:
    root = _parse_xml(data, source=name)
    if _local_name(root.tag) != "svg":
        raise ScorerError("invalid_svg", "SVG root element is missing")
    types: Counter[str] = Counter()
    ids: list[str] = []
    texts: list[str] = []
    views: list[str] = []
    dimensions: list[dict[str, str]] = []
    for element in root.iter():
        types[_local_name(element.tag)] += 1
        if "id" in element.attrib:
            ids.append(element.attrib["id"])
        text = " ".join("".join(element.itertext()).split()) if _local_name(element.tag) == "text" else ""
        if text:
            texts.append(text)
        if "data-view" in element.attrib:
            views.append(element.attrib["data-view"])
        if "data-dimension-id" in element.attrib:
            required = {"data-dimension-id", "data-model-value", "data-units"}
            if not required <= set(element.attrib):
                raise ScorerError("invalid_svg", "dimension annotation is missing model semantics")
            dimensions.append({key.removeprefix("data-"): element.attrib[key] for key in sorted(required)})
    if len(ids) != len(set(ids)):
        raise ScorerError("invalid_svg", "SVG contains duplicate element IDs")
    return {
        "element_types": dict(sorted(types.items())),
        "ids": ids,
        "texts": texts,
        "views": views,
        "dimensions": dimensions,
        "model_sha256": root.attrib.get("data-model-sha256"),
        "width": root.attrib.get("width"),
        "height": root.attrib.get("height"),
        "view_box": root.attrib.get("viewBox"),
    }


def parse_pdf(data: bytes, name: str) -> dict[str, Any]:
    try:
        reader = PdfReader(io.BytesIO(data), strict=True)
        if reader.is_encrypted:
            raise ScorerError("invalid_pdf", "encrypted PDF evidence is not accepted")
        pages = list(reader.pages)
        texts = [(page.extract_text() or "")[:20_000] for page in pages]
        media_boxes = [
            [float(page.mediabox.width), float(page.mediabox.height)] for page in pages
        ]
    except ScorerError:
        raise
    except Exception as exc:
        raise ScorerError("invalid_pdf", f"{name!r} is not a readable PDF") from exc
    return {"page_count": len(pages), "texts": texts, "media_boxes_points": media_boxes}


def parse_json(data: bytes, name: str) -> dict[str, Any]:
    return {"value": strict_json_loads(data, source=name), "sha256": sha256_bytes(data)}


def parse_package(data: bytes, name: str) -> dict[str, Any]:
    members = _read_zip(data, name)
    manifest_data = members.get("manifest.json")
    if manifest_data is None:
        raise ScorerError("invalid_package", "package is missing manifest.json")
    manifest = strict_json_loads(manifest_data, source="package manifest")
    if not isinstance(manifest, dict) or "schema_version" not in manifest:
        raise ScorerError("invalid_package", "package manifest schema is not closed")
    version = manifest["schema_version"]
    expected_keys = {
        "cad-package-manifest.v1": {"schema_version", "members"},
        "pack-and-go.v1": {
            "members",
            "metadata",
            "name",
            "schema_version",
            "version_link",
        },
    }.get(version)
    if expected_keys is None:
        raise ScorerError("invalid_package", "package manifest version is unsupported")
    if set(manifest) != expected_keys:
        raise ScorerError("invalid_package", "package manifest schema is not closed")
    if version == "pack-and-go.v1":
        metadata = manifest["metadata"]
        if not isinstance(metadata, dict) or set(metadata) != {
            "description",
            "material",
            "part_number",
            "vendor",
        }:
            raise ScorerError("invalid_package", "pack-and-go metadata schema is invalid")
        if any(not isinstance(value, str) or len(value) > 512 for value in metadata.values()):
            raise ScorerError("invalid_package", "pack-and-go metadata is invalid")
        if not isinstance(manifest["name"], str) or not 1 <= len(manifest["name"]) <= 128:
            raise ScorerError("invalid_package", "pack-and-go name is invalid")
        version_link = manifest["version_link"]
        if version_link is not None and (
            not isinstance(version_link, dict)
            or set(version_link)
            != {
                "commit_sha",
                "document_revision",
                "repository_id",
                "side_effect",
            }
            or version_link["side_effect"] != "none"
        ):
            raise ScorerError("invalid_package", "pack-and-go version link is invalid")
    declared = manifest["members"]
    if not isinstance(declared, list):
        raise ScorerError("invalid_package", "package members must be an array")
    by_path: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(declared):
        if not isinstance(item, dict) or set(item) != {"path", "sha256", "size_bytes"}:
            raise ScorerError("invalid_package", f"package member {index} schema is invalid")
        path = _safe_zip_path(item["path"])
        if path == "manifest.json" or path in by_path:
            raise ScorerError("invalid_package", f"duplicate package member {path!r}")
        by_path[path] = item
    actual = set(members) - {"manifest.json"}
    if actual != set(by_path):
        raise ScorerError("invalid_package", "package member set differs from manifest")
    for path, item in by_path.items():
        payload = members[path]
        if item["size_bytes"] != len(payload) or item["sha256"] != sha256_bytes(payload):
            raise ScorerError("invalid_package", f"package member {path!r} binding is invalid")
    return {
        "member_count": len(by_path),
        "members": sorted(by_path),
        "manifest_sha256": sha256_bytes(manifest_data),
    }


def _read_zip(data: bytes, name: str) -> dict[str, bytes]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as exc:
        raise ScorerError("invalid_archive", f"{name!r} is not a valid ZIP archive") from exc
    members: dict[str, bytes] = {}
    total = 0
    with archive:
        infos = archive.infolist()
        if not infos or len(infos) > MAX_ARCHIVE_MEMBERS:
            raise ScorerError("invalid_archive", "archive member count is outside limits")
        for info in infos:
            path = _safe_zip_path(info.filename)
            if path in members:
                raise ScorerError("invalid_archive", f"duplicate archive member {path!r}")
            mode = info.external_attr >> 16
            if mode and stat.S_ISLNK(mode):
                raise ScorerError("invalid_archive", f"archive member {path!r} is a symlink")
            if info.is_dir():
                continue
            total += info.file_size
            if total > MAX_ARCHIVE_UNCOMPRESSED:
                raise ScorerError("invalid_archive", "archive uncompressed size exceeds limit")
            if info.compress_size == 0 and info.file_size > 0:
                raise ScorerError("invalid_archive", "archive has an invalid compression ratio")
            if info.file_size > max(1, info.compress_size) * 200:
                raise ScorerError("invalid_archive", "archive compression ratio exceeds limit")
            payload = archive.read(info)
            if len(payload) != info.file_size:
                raise ScorerError("invalid_archive", f"archive member {path!r} is truncated")
            members[path] = payload
    return members


def _safe_zip_path(value: Any) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ScorerError("invalid_archive", "archive contains an unsafe path")
    normalized = value.rstrip("/")
    path = PurePosixPath(normalized)
    if not normalized or path.is_absolute() or any(
        part in {"", ".", ".."} for part in normalized.split("/")
    ):
        raise ScorerError("invalid_archive", f"archive path {value!r} is unsafe")
    return normalized


def _parse_xml(data: bytes, *, source: str) -> ElementTree.Element:
    if len(data) > MAX_XML_BYTES:
        raise ScorerError("invalid_xml", f"{source} exceeds XML size limit")
    head = data[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise ScorerError("invalid_xml", f"{source} contains a forbidden XML declaration")
    try:
        return ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise ScorerError("invalid_xml", f"{source} is not well-formed XML") from exc


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _subtract(first: tuple[float, ...], second: tuple[float, ...]) -> tuple[float, ...]:
    return tuple(a - b for a, b in zip(first, second, strict=True))


def _cross(first: tuple[float, ...], second: tuple[float, ...]) -> tuple[float, ...]:
    return (
        first[1] * second[2] - first[2] * second[1],
        first[2] * second[0] - first[0] * second[2],
        first[0] * second[1] - first[1] * second[0],
    )


def _dot(first: tuple[float, ...], second: tuple[float, ...]) -> float:
    return sum(a * b for a, b in zip(first, second, strict=True))


def _norm(value: tuple[float, ...]) -> float:
    return math.sqrt(_dot(value, value))


PARSERS: dict[str, Parser] = {
    "3mf": parse_3mf,
    "dxf": parse_dxf,
    "iges": parse_iges,
    "json": parse_json,
    "package": parse_package,
    "pdf": parse_pdf,
    "step": parse_step,
    "stl": parse_stl,
    "svg": parse_svg,
}
