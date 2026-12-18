"""Protocol-v1 provider for the Lattice parametric feature kernel."""

from __future__ import annotations

import copy
import hashlib
import math
import re
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .contracts import (
    MAX_ERROR_MESSAGE,
    MAX_PROTOCOL_DEPTH,
    MAX_PROTOCOL_ITEMS,
    MAX_PROTOCOL_STRING,
    PROTOCOL_VERSION,
    PROVIDER_ID,
    TOOL_VERSION,
    bounded_error,
)
from .descriptors import TOOL_IDS, build_descriptors, canonical_descriptor_json
from .schema_validation import SchemaValidationError, validate_schema

_CALL_FIELDS = {
    "arguments",
    "call_id",
    "dry_run",
    "generation",
    "tool_id",
    "tool_version",
    "workspace",
}
_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,127}$")
_GENERATION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_FORBIDDEN_TRANSIENT_KEYS = {
    "debug_kernel_index",
    "edge_index",
    "face_index",
    "index",
    "kernel_index",
    "raw_index",
    "topology_index",
    "vertex_index",
}


class RequestValidationError(ValueError):
    """A provider call does not conform to the versioned envelope."""

    def __init__(self, message: str, *, field: str | None = None) -> None:
        self.field = field
        super().__init__(message)


class CadFeatureToolsProvider:
    """Directly instantiable feature provider used before runtime integration."""

    protocol_version = PROTOCOL_VERSION
    provider_id = PROVIDER_ID

    def __init__(self, *, artifact_root: str | Path | None = None) -> None:
        self._descriptors = build_descriptors()
        self._by_id = {descriptor["tool_id"]: descriptor for descriptor in self._descriptors}
        self._artifact_root = _configured_artifact_root(artifact_root)

    def descriptors(self) -> tuple[dict[str, Any], ...]:
        """Return isolated, deterministically ordered descriptor mappings."""

        return tuple(copy.deepcopy(descriptor) for descriptor in self._descriptors)

    def descriptor(self, tool_id: str) -> dict[str, Any]:
        try:
            return copy.deepcopy(self._by_id[tool_id])
        except KeyError as exc:
            raise KeyError(f"unknown CAD tool {tool_id!r}") from exc

    def canonical_descriptors(self) -> str:
        return canonical_descriptor_json()

    def execute(self, call: Mapping[str, Any]) -> dict[str, Any]:
        """Validate and execute one tool call, always returning a bounded result."""

        try:
            request = _validate_call(call, self._by_id)
        except RequestValidationError as exc:
            return _failure(
                code="invalid_request",
                message=exc,
                details={"field": exc.field} if exc.field else None,
            )

        provenance = _call_provenance(request)
        if request["dry_run"]:
            return {
                "status": "dry_run",
                "artifacts": {
                    "canonical_ir": {
                        "tool_id": request["tool_id"],
                        "tool_version": request["tool_version"],
                        "arguments": _json_safe(request["arguments"]),
                    }
                },
                "measurements": {},
                "evidence": {
                    "request_validation": "pass",
                    "geometry_executed": False,
                },
                "warnings": ["dry_run validated the plan but produced no geometry evidence"],
                "provenance": provenance,
                "error": None,
            }

        try:
            _authorized_workspace(request, artifact_root=self._artifact_root)
        except RequestValidationError as exc:
            return _failure(
                code="invalid_request",
                message=exc,
                details={"field": exc.field} if exc.field else None,
                provenance=provenance,
            )

        try:
            if request["tool_id"].startswith("sketch."):
                from .sketch_adapter import execute_sketch_call

                backend = execute_sketch_call(request)
            else:
                backend = _execute_solid_call(
                    request,
                    artifact_root=self._artifact_root,
                )
            return _normalize_backend_result(backend, provenance=provenance)
        except Exception as exc:
            raw_code = getattr(exc, "code", "execution_error")
            code = raw_code if isinstance(raw_code, str) else "execution_error"
            return _failure(
                code=code[:80],
                message=exc,
                provenance=provenance,
            )


def create_provider(*, artifact_root: str | Path | None = None) -> CadFeatureToolsProvider:
    """Entry-point factory for ``lattice.cad_tools.v1``."""

    return CadFeatureToolsProvider(artifact_root=artifact_root)


def _validate_id(value: Any, *, field: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) > 128
        or not _ID_PATTERN.fullmatch(value)
    ):
        raise RequestValidationError(
            f"{field} must be a stable identifier",
            field=field,
        )
    return value


def _validate_call(
    call: Mapping[str, Any],
    descriptors: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    if not isinstance(call, Mapping):
        raise RequestValidationError("tool call must be a mapping")
    if any(not isinstance(key, str) for key in call):
        raise RequestValidationError("tool call keys must be strings")
    unknown = sorted(set(call) - _CALL_FIELDS)
    missing = sorted(_CALL_FIELDS - set(call))
    if missing:
        raise RequestValidationError(
            f"tool call is missing required field {missing[0]!r}",
            field=missing[0],
        )
    if unknown:
        raise RequestValidationError(
            f"tool call contains unsupported field {unknown[0]!r}",
            field=unknown[0],
        )
    call_id = _validate_id(call["call_id"], field="call_id")
    generation = call["generation"]
    if (
        not isinstance(generation, str)
        or len(generation) > 128
        or not _GENERATION_PATTERN.fullmatch(generation)
    ):
        raise RequestValidationError(
            "generation must be a path-safe stable identifier",
            field="generation",
        )
    tool_id = call["tool_id"]
    if not isinstance(tool_id, str) or tool_id not in descriptors:
        raise RequestValidationError("tool_id is not registered", field="tool_id")
    if call["tool_version"] != TOOL_VERSION:
        raise RequestValidationError(
            f"tool_version must be {TOOL_VERSION}",
            field="tool_version",
        )
    if type(call["dry_run"]) is not bool:
        raise RequestValidationError("dry_run must be a boolean", field="dry_run")
    workspace = call["workspace"]
    if not isinstance(workspace, str) or not workspace.strip() or "\x00" in workspace:
        raise RequestValidationError(
            "workspace must be a non-empty path string",
            field="workspace",
        )
    arguments = call["arguments"]
    if not isinstance(arguments, Mapping):
        raise RequestValidationError("arguments must be a mapping", field="arguments")
    if any(not isinstance(key, str) for key in arguments):
        raise RequestValidationError("argument keys must be strings", field="arguments")
    argument_schema = descriptors[tool_id]["input_schema"]["properties"]["arguments"]
    properties = argument_schema["properties"]
    argument_unknown = sorted(set(arguments) - set(properties))
    if argument_unknown:
        raise RequestValidationError(
            f"arguments contain unsupported field {argument_unknown[0]!r}",
            field=f"arguments.{argument_unknown[0]}",
        )
    for required in argument_schema["required"]:
        if required not in arguments:
            raise RequestValidationError(
                f"arguments are missing required field {required!r}",
                field=f"arguments.{required}",
            )
    _validate_conditional_arguments(tool_id, arguments)
    _reject_transient_topology_keys(arguments)
    try:
        validate_schema(call, descriptors[tool_id]["input_schema"])
    except SchemaValidationError as exc:
        raise RequestValidationError(str(exc), field=exc.path) from exc
    selector_schema = descriptors["solid.fillet"]["input_schema"]["properties"][
        "arguments"
    ]["properties"]["selector"]
    _validate_embedded_ir(arguments, selector_schema=selector_schema)
    return {
        "call_id": call_id,
        "tool_id": tool_id,
        "tool_version": TOOL_VERSION,
        "arguments": dict(arguments),
        "workspace": workspace,
        "generation": generation,
        "dry_run": call["dry_run"],
    }


def _validate_conditional_arguments(tool_id: str, arguments: Mapping[str, Any]) -> None:
    required_by_mode: dict[tuple[str, str], tuple[str, ...]] = {
        ("sketch.rectangle", "center"): ("center", "width", "height"),
        ("sketch.rectangle", "corners"): ("corner_a", "corner_b"),
        ("sketch.arc", "three_points"): ("start", "middle", "end"),
        ("sketch.arc", "tangent"): ("start", "end", "tangent"),
        ("sketch.arc", "center_endpoints"): ("center", "start", "end"),
    }
    mode = arguments.get("mode")
    for field in required_by_mode.get((tool_id, str(mode)), ()):
        if field not in arguments:
            raise RequestValidationError(
                f"{tool_id} mode {mode!r} requires {field!r}",
                field=f"arguments.{field}",
            )
    if tool_id == "sketch.circle":
        supplied = [name for name in ("radius", "diameter") if name in arguments]
        if len(supplied) != 1:
            raise RequestValidationError(
                "sketch.circle requires exactly one of radius or diameter",
                field="arguments.radius",
            )
    if "plan" in arguments and "document" in arguments:
        raise RequestValidationError(
            "solid calls accept plan or document, not both",
            field="arguments.document",
        )
    if tool_id == "solid.pattern":
        count = arguments.get("count")
        count_two = arguments.get("count_two", 1)
        if type(count) is int and type(count_two) is int:
            if count * count_two > MAX_PROTOCOL_ITEMS:
                raise RequestValidationError(
                    f"pattern requests more than {MAX_PROTOCOL_ITEMS} instances",
                    field="arguments.count",
                )
        pattern_type = arguments.get("pattern_type")
        distribution = arguments.get(
            "distribution",
            "spacing" if pattern_type == "rectangular" else "extent",
        )
        if pattern_type == "circular" and distribution == "spacing":
            angle = arguments.get("angle", 360)
            if (
                isinstance(angle, (int, float))
                and type(count) is int
                and angle * (count - 1) >= 360
            ):
                raise RequestValidationError(
                    "circular spacing would duplicate or pass the seed at 360 degrees",
                    field="arguments.angle",
                )
        if pattern_type == "path" and isinstance(arguments.get("path"), Mapping):
            path = arguments["path"]
            path_type = str(path.get("type", path.get("kind", "polyline"))).lower()
            if path_type != "helix":
                points = path.get("points", path.get("points_mm"))
                if not isinstance(points, (list, tuple)) or len(points) < 2:
                    raise RequestValidationError(
                        "path pattern requires at least two path points",
                        field="arguments.path.points",
                    )


def _reject_transient_topology_keys(value: Any, *, path: str = "arguments") -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise RequestValidationError("object keys must be strings", field=path)
            if key.lower() in _FORBIDDEN_TRANSIENT_KEYS:
                raise RequestValidationError(
                    "transient topology indexes cannot be persisted as selectors",
                    field=f"{path}.{key}",
                )
            _reject_transient_topology_keys(item, path=f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _reject_transient_topology_keys(item, path=f"{path}[{index}]")


def _validate_embedded_ir(
    arguments: Mapping[str, Any],
    *,
    selector_schema: Mapping[str, Any],
) -> None:
    """Validate stable records hidden behind the intentionally open IR fields."""

    for field in ("document", "plan"):
        raw = arguments.get(field)
        if raw is None:
            continue
        if not isinstance(raw, Mapping):
            raise RequestValidationError(
                f"arguments.{field} must be an object",
                field=f"arguments.{field}",
            )
        document_id = raw.get("document_id")
        identifier = raw.get("id")
        if document_id is None and identifier is None:
            raise RequestValidationError(
                f"arguments.{field} requires a stable document ID",
                field=f"arguments.{field}.document_id",
            )
        if document_id is not None:
            _validate_id(document_id, field=f"arguments.{field}.document_id")
        if identifier is not None:
            _validate_id(identifier, field=f"arguments.{field}.id")
        if document_id is not None and identifier is not None and document_id != identifier:
            raise RequestValidationError(
                f"arguments.{field} id and document_id must agree",
                field=f"arguments.{field}.document_id",
            )
        if field == "plan" and not isinstance(raw.get("features"), (list, tuple)):
            raise RequestValidationError(
                "arguments.plan requires a features array",
                field="arguments.plan.features",
            )
        _validate_ir_collections(
            raw,
            path=f"arguments.{field}",
            selector_schema=selector_schema,
        )
        _validate_ir_node(
            raw,
            path=f"arguments.{field}",
            selector_schema=selector_schema,
        )


def _validate_ir_collections(
    value: Mapping[str, Any],
    *,
    path: str,
    selector_schema: Mapping[str, Any],
) -> None:
    for collection in (
        "frames",
        "bodies",
        "sketches",
        "features",
        "feature_nodes",
        "selectors",
        "outputs",
    ):
        if collection not in value:
            continue
        raw = value[collection]
        if isinstance(raw, Mapping):
            records = list(raw.items())
        elif isinstance(raw, (list, tuple)):
            records = [(None, record) for record in raw]
        else:
            raise RequestValidationError(
                f"{path}.{collection} must be an array or ID-keyed object",
                field=f"{path}.{collection}",
            )
        identifiers: list[str] = []
        for index, (mapping_id, record) in enumerate(records):
            record_path = f"{path}.{collection}[{index}]"
            if mapping_id is not None:
                mapping_id = _validate_id(mapping_id, field=record_path)
            if not isinstance(record, Mapping):
                raise RequestValidationError(
                    f"{record_path} must be an object",
                    field=record_path,
                )
            record_id = record.get("id", mapping_id)
            if record_id is None:
                raise RequestValidationError(
                    f"{record_path} requires a stable ID",
                    field=f"{record_path}.id",
                )
            record_id = _validate_id(record_id, field=f"{record_path}.id")
            if mapping_id is not None and mapping_id != record_id:
                raise RequestValidationError(
                    f"{record_path} key and record ID must agree",
                    field=f"{record_path}.id",
                )
            identifiers.append(record_id)
            if collection == "selectors":
                _validate_embedded_selector(
                    record,
                    path=record_path,
                    selector_schema=selector_schema,
                )
        if len(identifiers) != len(set(identifiers)):
            raise RequestValidationError(
                f"{path}.{collection} contains duplicate stable IDs",
                field=f"{path}.{collection}",
            )


def _validate_ir_node(
    value: Any,
    *,
    path: str,
    selector_schema: Mapping[str, Any],
    selector_hint: bool = False,
) -> None:
    if isinstance(value, Mapping):
        if selector_hint or (
            ("target_kind" in value and "predicates" in value)
            or ("topology_type" in value and "geometry_class" in value)
        ):
            _validate_embedded_selector(
                value,
                path=path,
                selector_schema=selector_schema,
            )
        for key, item in value.items():
            child_path = f"{path}.{key}"
            lowered = key.lower()
            if lowered in _FORBIDDEN_TRANSIENT_KEYS:
                raise RequestValidationError(
                    "transient topology indexes cannot be persisted as selectors",
                    field=child_path,
                )
            if (key == "id" or key.endswith("_id")) and item is not None:
                _validate_id(item, field=child_path)
            elif key.endswith("_ids") or key in {
                "adjacency",
                "dependencies",
                "input_refs",
                "output_refs",
            }:
                if not isinstance(item, (list, tuple)):
                    raise RequestValidationError(
                        f"{child_path} must be an array of stable references",
                        field=child_path,
                    )
                for index, reference in enumerate(item):
                    if isinstance(reference, str):
                        _validate_id(reference, field=f"{child_path}[{index}]")
                    elif not isinstance(reference, Mapping):
                        raise RequestValidationError(
                            f"{child_path}[{index}] must be a stable ID or object",
                            field=f"{child_path}[{index}]",
                        )
            child_is_selector = key in {"face_selector", "selector"}
            if key == "remove_faces" and isinstance(item, (list, tuple)):
                for index, selector in enumerate(item):
                    _validate_ir_node(
                        selector,
                        path=f"{child_path}[{index}]",
                        selector_schema=selector_schema,
                        selector_hint=True,
                    )
                continue
            _validate_ir_node(
                item,
                path=child_path,
                selector_schema=selector_schema,
                selector_hint=child_is_selector,
            )
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _validate_ir_node(
                item,
                path=f"{path}[{index}]",
                selector_schema=selector_schema,
                selector_hint=selector_hint,
            )


def _validate_embedded_selector(
    value: Mapping[str, Any],
    *,
    path: str,
    selector_schema: Mapping[str, Any],
) -> None:
    if "predicates" in value or "target_kind" in value:
        try:
            validate_schema(value, selector_schema, path=path)
        except SchemaValidationError as exc:
            raise RequestValidationError(str(exc), field=exc.path) from exc
        return
    try:
        from cad_ir import SemanticSelector

        SemanticSelector.model_validate(value)
    except Exception as exc:
        raise RequestValidationError(
            "embedded semantic selector does not match a stable selector schema",
            field=path,
        ) from exc


def _execute_solid_call(
    request: Mapping[str, Any],
    *,
    artifact_root: Path | None,
) -> Any:
    from cad_generation.feature_kernel import execute_feature_plan

    arguments = dict(request["arguments"])
    raw_plan = arguments.pop("plan", None)
    document = arguments.pop("document", None)
    document_id = arguments.pop(
        "document_id",
        f"document-{request['call_id']}",
    )
    feature_id = arguments.pop(
        "feature_id",
        f"feature-{request['call_id']}",
    )
    replace_existing = arguments.pop("replace_existing", False)
    base_generation = arguments.pop("base_generation", None)
    operation = arguments.pop("operation", None)
    if raw_plan is not None:
        if not isinstance(raw_plan, Mapping):
            raise RequestValidationError("arguments.plan must be a mapping", field="arguments.plan")
        plan = copy.deepcopy(dict(raw_plan))
    elif isinstance(document, Mapping):
        plan = copy.deepcopy(dict(document))
    else:
        plan = {
            "document_id": document_id,
            "schema_version": 1,
            "features": [],
        }
    features = plan.setdefault("features", [])
    if not isinstance(features, list):
        raise RequestValidationError("plan features must be a list", field="arguments.plan")
    seed_feature_ids = [
        item.get("id")
        for item in features
        if isinstance(item, Mapping)
        and isinstance(item.get("id"), str)
        and item.get("id") != feature_id
    ]
    feature: dict[str, Any] = {
        "id": feature_id,
        "kind": request["tool_id"].removeprefix("solid."),
        "parameters": arguments,
        "dependencies": seed_feature_ids,
        "provenance": {
            "source": "cad_feature_tools.provider",
            "note": f"provider call {request['call_id']}",
        },
    }
    if operation is not None:
        feature["operation"] = operation
        feature["operation_explicit"] = True
    matching_indexes = [
        index
        for index, item in enumerate(features)
        if isinstance(item, Mapping) and item.get("id") == feature_id
    ]
    if matching_indexes:
        if len(matching_indexes) != 1:
            raise RequestValidationError(
                "plan contains duplicate feature IDs",
                field="arguments.plan.features",
            )
        if not replace_existing or base_generation != request["generation"]:
            raise RequestValidationError(
                "replacing a feature requires replace_existing=true and the current base_generation",
                field="arguments.replace_existing",
            )
        previous = features[matching_indexes[0]]
        if isinstance(previous, Mapping):
            feature["dependencies"] = copy.deepcopy(
                list(previous.get("dependencies", ()))
            )
        features[matching_indexes[0]] = feature
    elif replace_existing:
        raise RequestValidationError(
            "replace_existing requested a feature that is not in the plan",
            field="arguments.feature_id",
        )
    else:
        features.append(feature)
    artifact_workspace = _artifact_workspace(request, artifact_root=artifact_root)
    try:
        result = execute_feature_plan(
            plan,
            workspace=artifact_workspace,
            generation=request["generation"],
            dry_run=False,
            export_artifacts=True,
        )
    except BaseException:
        shutil.rmtree(artifact_workspace, ignore_errors=True)
        raise
    if result.status != "success":
        shutil.rmtree(artifact_workspace, ignore_errors=True)
    else:
        try:
            if not any(artifact_workspace.iterdir()):
                artifact_workspace.rmdir()
        except OSError:
            pass
    return result


def _normalize_backend_result(
    backend: Any,
    *,
    provenance: Mapping[str, Any],
) -> dict[str, Any]:
    if hasattr(backend, "as_mapping"):
        backend = backend.as_mapping()
    if not isinstance(backend, Mapping):
        raise TypeError("feature backend returned a non-mapping result")
    raw_status = backend.get("status", "failure")
    status = "success" if raw_status == "success" else "failure"
    warnings = backend.get("warnings", [])
    if not isinstance(warnings, (list, tuple)):
        warnings = [warnings]
    combined_provenance = dict(provenance)
    backend_provenance = backend.get("provenance")
    if isinstance(backend_provenance, Mapping):
        combined_provenance["feature_execution"] = _json_safe(backend_provenance)
    diagnostics = backend.get("diagnostics")
    error = backend.get("error")
    if status == "success" and error is not None:
        raise ValueError("feature backend returned an error with success status")
    if status == "success":
        _validate_success_evidence(backend, tool_id=str(provenance["tool_id"]))
    if status == "failure" and error is None:
        message: object = "feature execution failed"
        code = "feature_execution_failed"
        if isinstance(diagnostics, (list, tuple)) and diagnostics:
            first = diagnostics[0]
            if isinstance(first, Mapping):
                message = first.get("message", message)
                diagnostic_code = first.get("code", code)
                if isinstance(diagnostic_code, str):
                    code = diagnostic_code
            else:
                message = first
        error = bounded_error(code, message)
    elif error is not None:
        error = _json_safe(error)
    artifacts = backend.get("artifacts", {})
    if str(provenance["tool_id"]).startswith("solid."):
        artifacts = {
            "canonical_ir": backend.get("canonical_ir"),
            "deterministic_source": backend.get("source"),
            "dfm_facts": backend.get("dfm_facts"),
            "dfma_evaluation": backend.get("dfma_evaluation"),
            "files": artifacts,
            "preview_scene": backend.get("preview_scene"),
            "topology_map": backend.get("topology_map"),
        }
    return {
        "status": status,
        "artifacts": _json_safe(artifacts),
        "measurements": _json_safe(backend.get("measurements", {})),
        "evidence": _json_safe(backend.get("evidence", {})),
        "warnings": [_bounded_warning(item) for item in warnings],
        "provenance": _json_safe(combined_provenance),
        "error": error,
    }


def _validate_success_evidence(backend: Mapping[str, Any], *, tool_id: str) -> None:
    """Fail closed when a backend success omits its published proof contract."""

    artifacts = backend.get("artifacts")
    measurements = backend.get("measurements")
    evidence = backend.get("evidence")
    if not isinstance(artifacts, (Mapping, list, tuple)):
        raise ValueError("feature success omitted artifact records")
    if not isinstance(measurements, Mapping) or not isinstance(evidence, Mapping):
        raise ValueError("feature success omitted measurements or evidence")
    if tool_id.startswith("sketch."):
        if not isinstance(artifacts, Mapping) or not {
            "canonical_ir",
            "preview_scene",
        }.issubset(artifacts):
            raise ValueError("sketch success omitted canonical IR or preview data")
        required_evidence = {
            "entity_mapping",
            "independent_validation",
            "profile_state",
            "solver_status",
        }
        if not required_evidence.issubset(evidence):
            raise ValueError("sketch success omitted solver/profile evidence")
        if evidence["independent_validation"].get("passed") is not True:
            raise ValueError("sketch success was not independently validated")
        return

    required_fields = (
        "canonical_ir",
        "dfm_facts",
        "dfma_evaluation",
        "preview_scene",
        "source",
        "topology_map",
    )
    if any(backend.get(field) in (None, "", {}) for field in required_fields):
        raise ValueError("solid success omitted canonical artifacts")
    for field in ("bbox_mm", "is_valid", "solid_count", "watertight"):
        if field not in measurements:
            raise ValueError(f"solid success omitted {field} measurement")
    if measurements["is_valid"] is not True:
        raise ValueError("solid success reported invalid geometry")
    solid_count = measurements["solid_count"]
    if type(solid_count) is not int or solid_count < 0:
        raise ValueError("solid success reported an invalid solid count")
    watertight = measurements["watertight"]
    if type(watertight) is not bool:
        raise ValueError("solid success reported a non-boolean watertight result")
    _validate_measured_bounds(measurements["bbox_mm"])
    geometry_evidence = evidence.get("geometry")
    if not isinstance(geometry_evidence, Mapping) or geometry_evidence.get("status") != "passed":
        raise ValueError("solid success omitted public geometry validation evidence")
    profile_evidence = evidence.get("profile_compilation")
    if (
        not isinstance(profile_evidence, Mapping)
        or profile_evidence.get("schema_version") != 1
        or profile_evidence.get("status") not in {"passed", "not_applicable"}
        or not isinstance(profile_evidence.get("records"), list)
        or not isinstance(profile_evidence.get("toolchain"), Mapping)
    ):
        raise ValueError("solid success omitted profile compilation evidence")
    profile_records = profile_evidence["records"]
    if profile_evidence["status"] == "not_applicable" and profile_records:
        raise ValueError("inapplicable profile compilation evidence contains records")
    if profile_evidence["status"] == "passed" and (
        not profile_records
        or any(
            not isinstance(record, Mapping)
            or record.get("exact_kernel") is not True
            or not isinstance(record.get("feature_id"), str)
            or not isinstance(record.get("profile_id"), str)
            for record in profile_records
        )
    ):
        raise ValueError("profile compilation evidence is incomplete")
    artifact_types = {
        item.get("artifact_type")
        for item in artifacts
        if isinstance(item, Mapping)
    }
    required_types = {
        "canonical_ir",
        "deterministic_source",
        "dfm_facts",
        "dfma_evaluation",
        "preview_scene",
        "topology_map",
    }
    if not required_types.issubset(artifact_types):
        raise ValueError("solid success artifact manifest is incomplete")
    if solid_count > 0:
        if watertight is not True:
            raise ValueError("solid success reported non-watertight solid geometry")
        if not {"step", "stl"}.issubset(artifact_types):
            raise ValueError("solid success omitted STEP or STL export")
        artifact_evidence = evidence.get("artifacts")
        if (
            not isinstance(artifact_evidence, Mapping)
            or artifact_evidence.get("step_reimport_verified") is not True
        ):
            raise ValueError("solid success omitted STEP reimport verification")
        normalization = artifact_evidence.get("deterministic_normalization")
        if not isinstance(normalization, Mapping) or any(
            normalization.get(field) is not True
            for field in (
                "public_gltf_reverified",
                "public_stl_reverified",
                "step_reimport_verified",
            )
        ):
            raise ValueError("solid success omitted normalized public mesh verification")
    elif "applicability" not in geometry_evidence:
        raise ValueError("surface success omitted watertight applicability evidence")
    elif watertight is not False:
        raise ValueError("surface success made a watertight-solid claim")


def _validate_measured_bounds(value: Any) -> None:
    if not isinstance(value, Mapping) or set(value) != {"min", "max"}:
        raise ValueError("solid success reported malformed measured bounds")
    bounds: dict[str, tuple[float, float, float]] = {}
    for field in ("min", "max"):
        raw = value[field]
        if not isinstance(raw, (list, tuple)) or len(raw) != 3:
            raise ValueError("solid success reported malformed measured bounds")
        if any(
            not isinstance(item, (int, float))
            or isinstance(item, bool)
            or not math.isfinite(float(item))
            for item in raw
        ):
            raise ValueError("solid success reported non-finite measured bounds")
        bounds[field] = tuple(float(item) for item in raw)
    if any(
        bounds["min"][index] > bounds["max"][index]
        for index in range(3)
    ):
        raise ValueError("solid success reported inverted measured bounds")


def _bounded_warning(value: object) -> str:
    if isinstance(value, str):
        message = value
    elif isinstance(value, (int, float, bool)) or value is None:
        message = repr(value)
    else:
        message = type(value).__name__
    return " ".join(message.split())[:MAX_ERROR_MESSAGE]


def _call_provenance(request: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "call_id": request["call_id"],
        "generation": request["generation"],
        "protocol_version": PROTOCOL_VERSION,
        "provider_id": PROVIDER_ID,
        "tool_id": request["tool_id"],
        "tool_version": request["tool_version"],
    }


def _configured_artifact_root(value: str | Path | None) -> Path | None:
    if value is None:
        return None
    root = Path(value)
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ValueError("artifact_root must be an absolute existing non-symlink directory")
    return root.resolve(strict=True)


def _authorized_workspace(
    request: Mapping[str, Any],
    *,
    artifact_root: Path | None,
) -> Path:
    if artifact_root is None:
        raise RequestValidationError(
            "non-dry execution requires a provider-configured artifact root",
            field="workspace",
        )
    requested = Path(request["workspace"])
    if not requested.is_absolute():
        raise RequestValidationError(
            "workspace must be an absolute existing directory",
            field="workspace",
        )
    if requested.is_symlink() or not requested.is_dir():
        raise RequestValidationError(
            "workspace must be an existing non-symlink directory",
            field="workspace",
        )
    resolved = requested.resolve(strict=True)
    if resolved != artifact_root and artifact_root not in resolved.parents:
        raise RequestValidationError(
            "workspace is outside the provider-configured artifact root",
            field="workspace",
        )
    return resolved


def _artifact_workspace(
    request: Mapping[str, Any],
    *,
    artifact_root: Path | None,
) -> Path:
    resolved = _authorized_workspace(request, artifact_root=artifact_root)
    allocation_key = hashlib.sha256(
        f"{request['generation']}\0{request['call_id']}".encode()
    ).hexdigest()[:16]
    try:
        target = Path(
            tempfile.mkdtemp(
                prefix=f".cad-feature-{allocation_key}-",
                dir=resolved,
            )
        ).resolve(strict=True)
    except OSError as exc:
        raise RequestValidationError(
            "provider could not allocate a private artifact workspace",
            field="workspace",
        ) from exc
    if target.is_symlink() or resolved not in target.parents:
        shutil.rmtree(target, ignore_errors=True)
        raise RequestValidationError("artifact workspace escapes its root", field="workspace")
    return target


def _json_safe(value: Any, *, depth: int = 0) -> Any:
    if depth > MAX_PROTOCOL_DEPTH:
        raise ValueError("protocol result exceeds maximum nesting depth")
    if value is None or isinstance(value, (str, bool, int)):
        if isinstance(value, str) and len(value) > MAX_PROTOCOL_STRING:
            return value[:MAX_PROTOCOL_STRING]
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("protocol result contains a non-finite number")
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        if len(value) > MAX_PROTOCOL_ITEMS:
            raise ValueError("protocol result object contains too many fields")
        if any(not isinstance(key, str) for key in value):
            raise ValueError("protocol result object keys must be strings")
        return {
            key: _json_safe(item, depth=depth + 1)
            for key, item in sorted(value.items(), key=lambda pair: pair[0])
        }
    if isinstance(value, (list, tuple)):
        if len(value) > MAX_PROTOCOL_ITEMS:
            raise ValueError("protocol result array contains too many items")
        return [_json_safe(item, depth=depth + 1) for item in value]
    if hasattr(value, "model_dump"):
        return _json_safe(value.model_dump(mode="json"), depth=depth + 1)
    if hasattr(value, "as_mapping"):
        return _json_safe(value.as_mapping(), depth=depth + 1)
    raise TypeError(f"protocol result contains unsupported {type(value).__name__}")


def _failure(
    *,
    code: str,
    message: object,
    details: Mapping[str, Any] | None = None,
    provenance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "status": "failure",
        "artifacts": {},
        "measurements": {},
        "evidence": {},
        "warnings": [],
        "provenance": dict(provenance or {}),
        "error": bounded_error(code, message, details=details),
    }


__all__ = [
    "CadFeatureToolsProvider",
    "RequestValidationError",
    "TOOL_IDS",
    "create_provider",
]
