"""Safe CAD import/export, drawing cleanup, version linkage, and packaging."""

from __future__ import annotations

import json
import os
import re
import stat
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .contracts import (
    Diagnostic,
    DomainExecutionError,
    HandlerOutput,
    canonical_json,
    require_closed,
    require_enum,
    require_id,
    require_mapping,
    require_number,
    require_sha256,
    sha256_file,
)
from .step_export import export_deterministic_step
from .workspace import DomainWorkspace

_FORMATS = {"3mf", "dwg", "dxf", "iges", "step", "stl"}
_EXPORTS = {"3mf", "dxf", "iges", "package", "step", "stl"}
_COMMIT = re.compile(r"^[a-f0-9]{40}(?:[a-f0-9]{24})?$")
_SAFE_PACKAGE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def execute(
    plan: Mapping[str, Any],
    workspace: DomainWorkspace,
    *,
    units: str,
    input_artifacts: Sequence[Mapping[str, str]],
    artifact_resolver: Callable[[str, str, str], Path] | None,
) -> HandlerOutput:
    raw = require_mapping(plan, path="arguments.plan")
    require_closed(
        raw,
        required={"exports", "metadata"},
        optional={"cleanup", "dependencies", "package", "remote_sync", "source", "version_link"},
        path="arguments.plan",
    )
    exports = _exports(raw["exports"])
    metadata = _metadata(raw["metadata"])
    bindings = {item["artifact_id"]: dict(item) for item in input_artifacts}
    resolved: dict[str, Path] = {}
    source_record = None
    source_path = None
    source_format = None
    if "source" in raw:
        source_record, source_path = _resolve_artifact(
            raw["source"],
            bindings=bindings,
            artifact_resolver=artifact_resolver,
            path="arguments.plan.source",
            format_required=True,
        )
        source_format = source_record["format"]
        resolved[source_record["artifact_id"]] = source_path
        if source_format == "dwg":
            raise DomainExecutionError(
                "dwg_provider_unavailable",
                "DWG has no admitted lawful reliable parser on this host; use DXF or a reviewed external provider",
            )
    dependencies = []
    for index, item in enumerate(
        _sequence(raw.get("dependencies", []), "arguments.plan.dependencies", 128)
    ):
        record, path = _resolve_artifact(
            item,
            bindings=bindings,
            artifact_resolver=artifact_resolver,
            path=f"arguments.plan.dependencies[{index}]",
            format_required=False,
        )
        if record["artifact_id"] in resolved:
            raise DomainExecutionError(
                "duplicate_dependency", "package dependencies must be unique"
            )
        resolved[record["artifact_id"]] = path
        dependencies.append(record)
    shape = None
    import_evidence: dict[str, Any] = {"status": "not_requested"}
    dxf_document = None
    if source_path is not None and source_format in {"iges", "step", "stl"}:
        shape, import_evidence = _import_geometry(source_path, source_format)
    elif source_path is not None and source_format == "3mf":
        import_evidence = _inspect_3mf(source_path)
    elif source_path is not None and source_format == "dxf":
        dxf_document, import_evidence = _load_dxf(source_path)
    if "cleanup" in raw:
        if dxf_document is None:
            raise DomainExecutionError("cleanup_format", "purge/overkill requires a DXF source")
        cleanup = _cleanup_contract(raw["cleanup"])
        cleanup_evidence = _cleanup_dxf(dxf_document, cleanup)
    else:
        cleanup = None
        cleanup_evidence = {"status": "not_requested"}
    generated: list[dict[str, Any]] = []
    roundtrips: dict[str, Any] = {}
    for export_format in exports:
        if export_format == "package":
            continue
        if export_format == "dxf":
            if dxf_document is None:
                raise DomainExecutionError("dxf_export", "DXF export requires a DXF source")
            path = workspace.add_file("exchange.dxf", "dxf", media_type="image/vnd.dxf")
            dxf_document.saveas(path)
            roundtrips["dxf"] = _verify_dxf(path)
            generated.append(_generated("dxf", path, "image/vnd.dxf"))
            continue
        if shape is None:
            raise DomainExecutionError(
                "geometry_export",
                f"{export_format} export requires STEP, IGES, or STL source geometry",
            )
        if source_format == "stl" and export_format in {"iges", "step"}:
            raise DomainExecutionError(
                "mesh_to_brep",
                "mesh input cannot be represented as a fabricated exact B-rep export",
            )
        name = f"exchange.{export_format}"
        media = {
            "3mf": "model/3mf",
            "iges": "model/iges",
            "step": "model/step",
            "stl": "model/stl",
        }[export_format]
        artifact_type = "three-mf" if export_format == "3mf" else export_format
        path = workspace.add_file(name, artifact_type, media_type=media)
        _export_geometry(shape, path, export_format)
        roundtrips[export_format] = _verify_geometry_export(path, export_format)
        generated.append(_generated(export_format, path, media))
    version_link = _version_link(raw.get("version_link"))
    if version_link is not None:
        workspace.write_json("version-link.json", "version-link", version_link)
    remote_sync = _remote_sync(raw.get("remote_sync"))
    if remote_sync is not None:
        workspace.write_json("remote-sync-contract.json", "remote-sync-contract", remote_sync)
    package_evidence = {"status": "not_requested"}
    if "package" in exports:
        package_contract = _package_contract(raw.get("package"))
        package_path = workspace.add_file(
            "pack-and-go.zip", "package", media_type="application/zip"
        )
        package_evidence = _write_package(
            package_path,
            contract=package_contract,
            metadata=metadata,
            inputs=resolved,
            generated=generated,
            version_link=version_link,
        )
    elif "package" in raw:
        raise DomainExecutionError("package_contract", "package options require package export")
    state = {
        "cleanup": cleanup,
        "dependencies": dependencies,
        "exports": exports,
        "metadata": metadata,
        "remote_sync": remote_sync,
        "schema_version": "cad-data-exchange-plan.v1",
        "source": source_record,
        "units": units,
        "version_link": version_link,
    }
    workspace.write_json("exchange-state.json", "exchange-state", state)
    evidence = {
        "cleanup": cleanup_evidence,
        "dependency_closure": {
            "count": len(resolved),
            "ids": sorted(resolved),
            "status": "complete",
        },
        "exports": exports,
        "import": import_evidence,
        "metadata": metadata,
        "package": package_evidence,
        "roundtrips": roundtrips,
        "safe_parsing": {
            "embedded_code_executed": False,
            "hooks_executed": False,
            "macros_executed": False,
        },
        "version_link": version_link,
    }
    workspace.write_json("exchange-evidence.json", "evidence", evidence)
    diagnostics = []
    if remote_sync is not None:
        diagnostics.append(
            Diagnostic(
                "exchange.remote_sync_contract",
                "info",
                "Remote sync is emitted as an explicit external-mutation contract and is not executed by the CAD parser.",
            )
        )
    diagnostics.append(
        Diagnostic(
            "exchange.safe_parse",
            "info",
            "CAD and package inputs are parsed as data; macros, hooks, and embedded instructions are never executed.",
        )
    )
    return HandlerOutput(evidence=evidence, diagnostics=diagnostics)


def _resolve_artifact(
    value: Any,
    *,
    bindings: Mapping[str, Mapping[str, str]],
    artifact_resolver: Callable[[str, str, str], Path] | None,
    path: str,
    format_required: bool,
) -> tuple[dict[str, str], Path]:
    item = require_mapping(value, path=path)
    required = {"artifact_id", "sha256"} | ({"format"} if format_required else set())
    require_closed(
        item, required=required, optional={"format"} if not format_required else set(), path=path
    )
    artifact_id = require_id(item["artifact_id"], path=f"{path}.artifact_id")
    digest = require_sha256(item["sha256"], path=f"{path}.sha256")
    binding = bindings.get(artifact_id)
    if binding is None or binding["sha256"] != digest or artifact_resolver is None:
        raise DomainExecutionError("artifact_binding", f"{artifact_id} is not an admitted input")
    resolved = artifact_resolver(artifact_id, digest, binding["media_type"])
    if resolved.is_symlink() or not resolved.is_file() or sha256_file(resolved) != digest:
        raise DomainExecutionError("artifact_binding", f"{artifact_id} changed after admission")
    if resolved.stat().st_size <= 0 or resolved.stat().st_size > 64 * 1024 * 1024:
        raise DomainExecutionError("artifact_size", f"{artifact_id} has invalid size")
    format_name = (
        require_enum(item["format"], _FORMATS, path=f"{path}.format")
        if "format" in item
        else _format_from_media(binding["media_type"])
    )
    if format_name in {"dwg"} or _looks_executable(binding["media_type"], resolved):
        if format_name != "dwg":
            raise DomainExecutionError(
                "unsafe_artifact", "executable or scripted package input is forbidden"
            )
    return (
        {
            "artifact_id": artifact_id,
            "format": format_name,
            "media_type": binding["media_type"],
            "sha256": digest,
        },
        resolved,
    )


def _import_geometry(path: Path, format_name: str) -> tuple[Any, dict[str, Any]]:
    import cadquery as cq

    if format_name == "step":
        shape = cq.importers.importStep(str(path)).val()
    elif format_name == "iges":
        shape = _read_iges(path)
    else:
        shape = _read_stl(path)
    if shape.wrapped.IsNull() or not shape.isValid():
        raise DomainExecutionError("geometry_import", f"{format_name} geometry is invalid")
    box = shape.BoundingBox()
    return shape, {
        "body_count": len(shape.Solids()) or len(shape.Shells()),
        "bounds_mm": [box.xlen, box.ylen, box.zlen],
        "format": format_name,
        "status": "passed",
        "valid": True,
    }


def _read_iges(path: Path) -> Any:
    import cadquery as cq
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.IGESControl import IGESControl_Reader

    reader = IGESControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise DomainExecutionError("iges_import", "IGES reader rejected the file")
    reader.TransferRoots()
    return cq.Shape(reader.OneShape())


def _read_stl(path: Path) -> Any:
    import cadquery as cq
    from OCP.StlAPI import StlAPI_Reader
    from OCP.TopoDS import TopoDS_Shape

    native = TopoDS_Shape()
    if not StlAPI_Reader().Read(native, str(path)):
        raise DomainExecutionError("stl_import", "STL reader rejected the file")
    return cq.Shape(native)


def _export_geometry(shape: Any, path: Path, format_name: str) -> None:
    import cadquery as cq

    if format_name == "iges":
        from OCP.IGESControl import IGESControl_Writer

        writer = IGESControl_Writer("MM", 1)
        writer.AddShape(shape.wrapped)
        writer.ComputeModel()
        if not writer.Write(str(path)):
            raise DomainExecutionError("iges_export", "IGES writer failed")
    elif format_name == "step":
        export_deterministic_step(shape, path)
    else:
        export_type = {"3mf": "3MF", "stl": "STL"}[format_name]
        cq.exporters.export(shape, str(path), exportType=export_type)
    if not path.is_file() or path.stat().st_size <= 0:
        raise DomainExecutionError("geometry_export", f"{format_name} export was not produced")
    os.chmod(path, 0o600)


def _verify_geometry_export(path: Path, format_name: str) -> dict[str, Any]:
    if format_name == "3mf":
        return _inspect_3mf(path)
    shape, evidence = _import_geometry(path, format_name)
    evidence["sha256"] = sha256_file(path)
    evidence["topology"] = {
        "faces": len(shape.Faces()),
        "shells": len(shape.Shells()),
        "solids": len(shape.Solids()),
    }
    return evidence


def _inspect_3mf(path: Path) -> dict[str, Any]:
    import xml.etree.ElementTree as ET

    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)) or "3D/3dmodel.model" not in names:
                raise DomainExecutionError("three_mf", "3MF package has invalid members")
            for info in archive.infolist():
                _safe_zip_member(info)
            root = ET.fromstring(archive.read("3D/3dmodel.model"))
    except (OSError, zipfile.BadZipFile, ET.ParseError) as exc:
        raise DomainExecutionError("three_mf", "3MF package is malformed") from exc
    vertices = sum(1 for item in root.iter() if item.tag.rsplit("}", 1)[-1] == "vertex")
    triangles = sum(1 for item in root.iter() if item.tag.rsplit("}", 1)[-1] == "triangle")
    if vertices < 3 or triangles < 1:
        raise DomainExecutionError("three_mf", "3MF mesh is empty")
    return {
        "format": "3mf",
        "sha256": sha256_file(path),
        "status": "passed",
        "triangle_count": triangles,
        "vertex_count": vertices,
    }


def _load_dxf(path: Path) -> tuple[Any, dict[str, Any]]:
    import ezdxf

    try:
        document = ezdxf.readfile(path)
    except (OSError, ezdxf.DXFError) as exc:
        raise DomainExecutionError("dxf_import", "DXF parser rejected the file") from exc
    auditor = document.audit()
    if auditor.has_errors:
        raise DomainExecutionError("dxf_import", "DXF structural audit failed")
    counts: dict[str, int] = {}
    for entity in document.modelspace():
        counts[entity.dxftype()] = counts.get(entity.dxftype(), 0) + 1
    return document, {
        "entity_counts": dict(sorted(counts.items())),
        "format": "dxf",
        "status": "passed",
    }


def _cleanup_contract(value: Any) -> dict[str, Any]:
    item = require_mapping(value, path="arguments.plan.cleanup")
    require_closed(item, required={"overkill_tolerance", "purge"}, path="arguments.plan.cleanup")
    if type(item["purge"]) is not bool:
        raise DomainExecutionError("cleanup_purge", "cleanup.purge must be boolean")
    return {
        "overkill_tolerance": require_number(
            item["overkill_tolerance"],
            path="arguments.plan.cleanup.overkill_tolerance",
            minimum=1e-9,
            maximum=10.0,
        ),
        "purge": item["purge"],
    }


def _cleanup_dxf(document: Any, contract: Mapping[str, Any]) -> dict[str, Any]:
    tolerance = contract["overkill_tolerance"]
    msp = document.modelspace()
    seen: set[tuple[Any, ...]] = set()
    removed = 0
    for entity in list(msp):
        key = _dxf_geometry_key(entity, tolerance)
        if key is not None and key in seen:
            msp.delete_entity(entity)
            removed += 1
        elif key is not None:
            seen.add(key)
    purged_layers = 0
    if contract["purge"]:
        used = {str(entity.dxf.layer) for layout in document.layouts for entity in layout}
        for layer in list(document.layers):
            if layer.dxf.name not in {"0", "Defpoints"} and layer.dxf.name not in used:
                document.layers.remove(layer.dxf.name)
                purged_layers += 1
    return {
        "duplicates_removed": removed,
        "purged_layers": purged_layers,
        "status": "passed",
        "tolerance": tolerance,
    }


def _dxf_geometry_key(entity: Any, tolerance: float) -> tuple[Any, ...] | None:
    def q(value: float) -> int:
        return round(float(value) / tolerance)

    kind = entity.dxftype()
    layer = str(entity.dxf.layer)
    if kind == "LINE":
        first = (q(entity.dxf.start.x), q(entity.dxf.start.y), q(entity.dxf.start.z))
        second = (q(entity.dxf.end.x), q(entity.dxf.end.y), q(entity.dxf.end.z))
        return kind, layer, *sorted((first, second))
    if kind == "CIRCLE":
        return kind, layer, q(entity.dxf.center.x), q(entity.dxf.center.y), q(entity.dxf.radius)
    if kind == "LWPOLYLINE":
        return (
            kind,
            layer,
            bool(entity.closed),
            tuple((q(point[0]), q(point[1])) for point in entity.get_points("xy")),
        )
    return None


def _verify_dxf(path: Path) -> dict[str, Any]:
    document, evidence = _load_dxf(path)
    evidence["layer_count"] = len(document.layers)
    evidence["sha256"] = sha256_file(path)
    return evidence


def _metadata(value: Any) -> dict[str, str | None]:
    item = require_mapping(value, path="arguments.plan.metadata")
    require_closed(
        item,
        required={"material", "part_number", "vendor"},
        optional={"description"},
        path="arguments.plan.metadata",
    )
    result: dict[str, str | None] = {}
    for key in ("description", "material", "part_number", "vendor"):
        value = item.get(key)
        if value is None and key == "description":
            result[key] = None
        elif not isinstance(value, str) or not value.strip() or len(value) > 256:
            raise DomainExecutionError("exchange_metadata", f"metadata.{key} must be bounded text")
        else:
            result[key] = value.strip()
    return result


def _version_link(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    item = require_mapping(value, path="arguments.plan.version_link")
    require_closed(
        item,
        required={"commit_sha", "document_revision", "repository_id"},
        path="arguments.plan.version_link",
    )
    commit = item["commit_sha"]
    if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
        raise DomainExecutionError("version_commit", "version link requires a full Git commit SHA")
    return {
        "commit_sha": commit,
        "document_revision": _bounded(item["document_revision"], "document_revision"),
        "repository_id": require_id(
            item["repository_id"], path="arguments.plan.version_link.repository_id"
        ),
        "side_effect": "none",
    }


def _remote_sync(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    item = require_mapping(value, path="arguments.plan.remote_sync")
    require_closed(
        item,
        required={"direction", "expected_revision", "perform", "remote_id"},
        path="arguments.plan.remote_sync",
    )
    if item["perform"] is not False:
        raise DomainExecutionError(
            "external_mutation_required",
            "CAD data handler cannot silently execute remote sync; hand the explicit contract to the approved external-mutation workflow",
        )
    return {
        "direction": require_enum(
            item["direction"], {"pull", "push"}, path="arguments.plan.remote_sync.direction"
        ),
        "expected_revision": _bounded(item["expected_revision"], "expected_revision"),
        "perform": False,
        "remote_id": require_id(item["remote_id"], path="arguments.plan.remote_sync.remote_id"),
        "requires_approval": True,
        "side_effect": "external_mutation_if_executed_elsewhere",
    }


def _package_contract(value: Any) -> dict[str, Any]:
    if value is None:
        raise DomainExecutionError("package_contract", "package export requires package options")
    item = require_mapping(value, path="arguments.plan.package")
    require_closed(item, required={"name"}, path="arguments.plan.package")
    name = item["name"]
    if not isinstance(name, str) or not _SAFE_PACKAGE_NAME.fullmatch(name):
        raise DomainExecutionError("package_name", "package name is invalid")
    return {"name": name, "schema_version": "pack-and-go.v1"}


def _write_package(
    path: Path,
    *,
    contract: Mapping[str, Any],
    metadata: Mapping[str, Any],
    inputs: Mapping[str, Path],
    generated: Sequence[Mapping[str, Any]],
    version_link: Mapping[str, Any] | None,
) -> dict[str, Any]:
    members: list[dict[str, Any]] = []
    sources: list[tuple[str, Path]] = []
    for artifact_id, source in sorted(inputs.items()):
        sources.append(
            (f"artifacts/{_safe_member_name(artifact_id)}{source.suffix.casefold()}", source)
        )
    for item in sorted(generated, key=lambda value: value["id"]):
        sources.append(
            (
                f"generated/{_safe_member_name(item['id'])}{item['path'].suffix.casefold()}",
                item["path"],
            )
        )
    if len({name for name, _ in sources}) != len(sources):
        raise DomainExecutionError("package_collision", "package member names collide")
    for name, source in sources:
        members.append(
            {"path": name, "sha256": sha256_file(source), "size_bytes": source.stat().st_size}
        )
    manifest = {
        "members": members,
        "metadata": dict(metadata),
        "name": contract["name"],
        "schema_version": contract["schema_version"],
        "version_link": version_link,
    }
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        _zip_bytes(archive, "manifest.json", (canonical_json(manifest) + "\n").encode())
        for name, source in sources:
            _zip_bytes(archive, name, source.read_bytes())
    os.chmod(path, 0o600)
    return _verify_package(path, manifest)


def _verify_package(path: Path, expected: Mapping[str, Any]) -> dict[str, Any]:
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)) or "manifest.json" not in names:
                raise DomainExecutionError("package_members", "package member set is invalid")
            for info in archive.infolist():
                _safe_zip_member(info)
            manifest = json.loads(archive.read("manifest.json"))
            if manifest != expected:
                raise DomainExecutionError("package_manifest", "package manifest changed")
            for member in manifest["members"]:
                content = archive.read(member["path"])
                import hashlib

                if (
                    len(content) != member["size_bytes"]
                    or hashlib.sha256(content).hexdigest() != member["sha256"]
                ):
                    raise DomainExecutionError("package_hash", "package member hash changed")
    except (OSError, zipfile.BadZipFile, KeyError, json.JSONDecodeError) as exc:
        raise DomainExecutionError("package_parse", "package is malformed") from exc
    return {
        "manifest_sha256": __import__("hashlib")
        .sha256(canonical_json(expected).encode())
        .hexdigest(),
        "member_count": len(expected["members"]),
        "sha256": sha256_file(path),
        "status": "passed",
    }


def _zip_bytes(archive: zipfile.ZipFile, name: str, content: bytes) -> None:
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (stat.S_IFREG | 0o600) << 16
    info.create_system = 3
    archive.writestr(info, content)


def _safe_zip_member(info: zipfile.ZipInfo) -> None:
    member = Path(info.filename)
    mode = info.external_attr >> 16
    if (
        info.filename.startswith("/")
        or "\\" in info.filename
        or ".." in member.parts
        or member.is_absolute()
        or stat.S_ISLNK(mode)
        or info.file_size > 64 * 1024 * 1024
    ):
        raise DomainExecutionError("package_member", "package contains an unsafe member")


def _generated(kind: str, path: Path, media_type: str) -> dict[str, Any]:
    return {"id": f"export-{kind}", "kind": kind, "media_type": media_type, "path": path}


def _exports(value: Any) -> list[str]:
    result = _sequence(value, "arguments.plan.exports", 16)
    if any(item not in _EXPORTS for item in result) or len(set(result)) != len(result):
        raise DomainExecutionError("exchange_exports", "data exchange exports are invalid")
    return sorted(result)


def _format_from_media(media_type: str) -> str:
    mapping = {
        "image/vnd.dxf": "dxf",
        "model/3mf": "3mf",
        "model/iges": "iges",
        "model/step": "step",
        "model/stl": "stl",
    }
    try:
        return mapping[media_type]
    except KeyError as exc:
        raise DomainExecutionError(
            "artifact_media", "dependency media type is not an admitted CAD format"
        ) from exc


def _looks_executable(media_type: str, path: Path) -> bool:
    forbidden_media = {
        "application/x-executable",
        "application/x-python",
        "text/x-python",
        "text/x-shellscript",
    }
    forbidden_suffix = {".app", ".bat", ".cmd", ".com", ".exe", ".js", ".lsp", ".py", ".scr", ".sh"}
    return media_type in forbidden_media or path.suffix.casefold() in forbidden_suffix


def _safe_member_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "-", value)[:128]


def _bounded(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise DomainExecutionError("exchange_text", f"{field} must be bounded text")
    return value.strip()


def _sequence(value: Any, path: str, maximum: int) -> list[Any]:
    if not isinstance(value, list) or len(value) > maximum:
        raise DomainExecutionError("invalid_array", f"{path} must be a bounded array", path=path)
    return value
