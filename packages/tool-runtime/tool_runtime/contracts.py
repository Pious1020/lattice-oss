"""Strict, dependency-free contracts for registered tool descriptors."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any


NAMESPACE = "lattice.cad_tools.v1"
_SEMVER = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_TOOL_ID = re.compile(r"^[a-z][a-z0-9_.-]{2,127}$")
_ARTIFACT_ID = re.compile(r"^[a-z][a-z0-9_.-]{2,127}$")
_ARTIFACT_KIND = re.compile(r"^[a-z][a-z0-9_.-]{2,127}$")
_MEDIA_TYPE = re.compile(r"^[a-z0-9.+-]+/[a-z0-9.+-]+$")
_GENERATION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,255}$")
_JSON_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}
_RISK = {"read", "analysis", "mutation", "manufacturing"}
_CONTAINMENT = {"none", "contained"}
_SCHEMA_KEYS = {
    "$schema",
    "additionalProperties",
    "allOf",
    "const",
    "enum",
    "exclusiveMaximum",
    "exclusiveMinimum",
    "items",
    "maxItems",
    "maxLength",
    "maximum",
    "minItems",
    "minLength",
    "minimum",
    "oneOf",
    "pattern",
    "prefixItems",
    "properties",
    "required",
    "type",
}


class ContractError(ValueError):
    """A descriptor, argument, or result is not admitted by the runtime."""


def canonical_json(value: Any) -> str:
    """Return strict, deterministic JSON or reject non-JSON/non-finite data."""

    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ContractError("value must be strict JSON") from exc


def digest_json(value: Any) -> str:
    import hashlib

    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _is_number(value: Any) -> bool:
    if type(value) is int:
        return True
    return type(value) is float and math.isfinite(value)


def validate_json(value: Any, schema: dict[str, Any], path: str = "$") -> None:
    """Validate the deterministic provider JSON-Schema subset.

    The supported surface intentionally includes the structural Draft 2020-12
    features used by the in-repository CAD providers. It remains closed:
    references, executable extensions, unevaluated properties, and arbitrary
    custom keywords are rejected during descriptor admission.
    """

    if not isinstance(schema, dict):
        raise ContractError(f"{path}: schema must be an object")
    unknown = set(schema) - _SCHEMA_KEYS
    if unknown:
        raise ContractError(f"{path}: unsupported schema keywords: {sorted(unknown)!r}")

    for index, branch in enumerate(schema.get("allOf", ())):
        validate_json(value, branch, f"{path}.allOf[{index}]")
    one_of = schema.get("oneOf")
    if one_of is not None:
        matches = 0
        for branch in one_of:
            try:
                validate_json(value, branch, path)
            except ContractError:
                continue
            matches += 1
        if matches != 1:
            raise ContractError(f"{path}: value must match exactly one schema branch")
    if "const" in schema and value != schema["const"]:
        raise ContractError(f"{path}: value does not match const")
    if "enum" in schema:
        enum = schema["enum"]
        if not isinstance(enum, list) or value not in enum:
            raise ContractError(f"{path}: value is not an allowed enum member")

    expected = schema.get("type")
    if expected is not None:
        expected_types = (expected,) if isinstance(expected, str) else tuple(expected)
        if not any(_matches_type(value, item) for item in expected_types):
            label = expected if isinstance(expected, str) else "/".join(expected_types)
            raise ContractError(f"{path}: expected {label}")

    if type(value) is dict:
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, dict) or not isinstance(required, list):
            raise ContractError(f"{path}: object schema is invalid")
        if any(not isinstance(name, str) for name in properties) or any(
            not isinstance(name, str) for name in required
        ):
            raise ContractError(f"{path}: object keys must be strings")
        missing = set(required) - set(value)
        if missing:
            raise ContractError(f"{path}: missing required field(s): {sorted(missing)!r}")
        declared_types = (
            (expected,)
            if isinstance(expected, str)
            else tuple(expected)
            if isinstance(expected, list)
            else ()
        )
        additional = schema.get("additionalProperties", "object" not in declared_types)
        if not isinstance(additional, bool):
            raise ContractError(f"{path}: additionalProperties must be boolean")
        extra = set(value) - set(properties)
        if extra and not additional:
            raise ContractError(f"{path}: unexpected field(s): {sorted(extra)!r}")
        for name, child in properties.items():
            if name in value:
                validate_json(value[name], child, f"{path}.{name}")
    elif type(value) is list:
        _validate_bound(value, schema, "minItems", "maxItems", path)
        prefixes = schema.get("prefixItems", [])
        for index, prefix in enumerate(prefixes):
            if index < len(value):
                validate_json(value[index], prefix, f"{path}[{index}]")
        items = schema.get("items")
        if items is not None:
            for index, item in enumerate(value[len(prefixes) :], start=len(prefixes)):
                validate_json(item, items, f"{path}[{index}]")
        elif len(value) > len(prefixes):
            raise ContractError(f"{path}: array contains items outside prefixItems")
    elif type(value) is str:
        _validate_bound(value, schema, "minLength", "maxLength", path)
        pattern = schema.get("pattern")
        if pattern is not None and re.search(pattern, value) is None:
            raise ContractError(f"{path}: string does not match pattern")
    elif _is_number(value):
        _validate_bound(value, schema, "minimum", "maximum", path)
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            raise ContractError(f"{path}: violates exclusiveMinimum")
        if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
            raise ContractError(f"{path}: violates exclusiveMaximum")


def validate_schema(schema: Any, path: str = "$") -> None:
    """Validate supported schema structure without requiring a sample value."""

    if not isinstance(schema, dict):
        raise ContractError(f"{path}: schema must be an object")
    expected = schema.get("type")
    if expected is not None:
        expected_types = [expected] if isinstance(expected, str) else expected
        if (
            not isinstance(expected_types, list)
            or not expected_types
            or any(item not in _JSON_TYPES for item in expected_types)
            or len(expected_types) != len(set(expected_types))
        ):
            raise ContractError(f"{path}: schema has an unsupported type")
    unknown = set(schema) - _SCHEMA_KEYS
    if unknown:
        raise ContractError(f"{path}: unsupported schema keywords: {sorted(unknown)!r}")
    if "$schema" in schema and not isinstance(schema["$schema"], str):
        raise ContractError(f"{path}: $schema must be text")
    if "const" in schema:
        canonical_json(schema["const"])
    if "enum" in schema and (
        not isinstance(schema["enum"], list) or not schema["enum"]
    ):
        raise ContractError(f"{path}: enum must be a non-empty list")
    if "enum" in schema:
        canonical_json(schema["enum"])
    if "properties" in schema or "required" in schema:
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, dict) or not isinstance(required, list):
            raise ContractError(f"{path}: object schema is invalid")
        if (
            any(not isinstance(name, str) for name in properties)
            or any(not isinstance(name, str) for name in required)
            or len(required) != len(set(required))
        ):
            raise ContractError(f"{path}: object required/properties are invalid")
        if "additionalProperties" in schema and not isinstance(schema["additionalProperties"], bool):
            raise ContractError(f"{path}: additionalProperties must be boolean")
        for name, child in properties.items():
            validate_schema(child, f"{path}.{name}")
    if "items" in schema:
        if not isinstance(schema["items"], dict):
            raise ContractError(f"{path}: array items must be a schema")
        validate_schema(schema["items"], f"{path}[]")
    if "prefixItems" in schema:
        prefixes = schema["prefixItems"]
        if not isinstance(prefixes, list):
            raise ContractError(f"{path}: prefixItems must be a list")
        for index, child in enumerate(prefixes):
            validate_schema(child, f"{path}[{index}]")
    if expected == "array" and "items" not in schema and "prefixItems" not in schema:
        raise ContractError(f"{path}: array schema requires items or prefixItems")
    for keyword in ("allOf", "oneOf"):
        branches = schema.get(keyword)
        if branches is None:
            continue
        if not isinstance(branches, list) or not branches:
            raise ContractError(f"{path}: {keyword} must be a non-empty list")
        for index, child in enumerate(branches):
            validate_schema(child, f"{path}.{keyword}[{index}]")
    if "pattern" in schema:
        if not isinstance(schema["pattern"], str):
            raise ContractError(f"{path}: pattern must be text")
        try:
            re.compile(schema["pattern"])
        except re.error as exc:
            raise ContractError(f"{path}: pattern must compile") from exc
    for bound in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
        if bound in schema and not _is_number(schema[bound]):
            raise ContractError(f"{path}: {bound} must be finite numeric")
    for bound in ("minLength", "maxLength", "minItems", "maxItems"):
        value = schema.get(bound)
        if bound in schema and (
            isinstance(value, bool) or not isinstance(value, int) or value < 0
        ):
            raise ContractError(f"{path}: {bound} must be a non-negative integer")
    for lower, upper in (
        ("minimum", "maximum"),
        ("exclusiveMinimum", "exclusiveMaximum"),
        ("minLength", "maxLength"),
        ("minItems", "maxItems"),
    ):
        if lower in schema and upper in schema and schema[lower] > schema[upper]:
            raise ContractError(f"{path}: {lower} exceeds {upper}")


def _matches_type(value: Any, expected: str) -> bool:
    return {
        "object": type(value) is dict,
        "array": type(value) is list,
        "string": type(value) is str,
        "number": _is_number(value),
        "integer": type(value) is int,
        "boolean": type(value) is bool,
        "null": value is None,
    }[expected]


def _validate_bound(value: Any, schema: dict[str, Any], lower: str, upper: str, path: str) -> None:
    size = len(value) if lower in {"minLength", "minItems"} else value
    if lower in schema and (not _is_number(schema[lower]) or size < schema[lower]):
        raise ContractError(f"{path}: violates {lower}")
    if upper in schema and (not _is_number(schema[upper]) or size > schema[upper]):
        raise ContractError(f"{path}: violates {upper}")


@dataclass(frozen=True)
class ToolDescriptor:
    """A versioned, static and model-safe tool admission record."""

    namespace: str
    tool_number: int
    tool_id: str
    version: str
    description: str
    parameters: dict[str, Any]
    result: dict[str, Any]
    capabilities: tuple[str, ...] = ()
    risk: str = "read"
    approval_required: bool = False
    containment: str = "none"
    timeout_s: float = 10.0
    max_retries: int = 0

    def __post_init__(self) -> None:
        if self.namespace != NAMESPACE:
            raise ContractError("descriptor namespace is unsupported")
        if isinstance(self.tool_number, bool) or not isinstance(self.tool_number, int) or not 1 <= self.tool_number <= 999:
            raise ContractError("descriptor tool_number must be a positive bounded integer")
        if not isinstance(self.tool_id, str) or not _TOOL_ID.fullmatch(self.tool_id):
            raise ContractError("descriptor tool_id is invalid")
        if not isinstance(self.version, str) or not _SEMVER.fullmatch(self.version):
            raise ContractError("descriptor version must be semantic version text")
        if not isinstance(self.description, str) or not 1 <= len(self.description) <= 2_000:
            raise ContractError("descriptor description must be bounded text")
        validate_schema(self.parameters)
        validate_schema(self.result)
        if self.parameters.get("type") != "object" or self.result.get("type") != "object":
            raise ContractError("tool parameters and result schemas must be objects")
        if self.risk not in _RISK or not isinstance(self.approval_required, bool):
            raise ContractError("descriptor risk or approval contract is invalid")
        if self.containment not in _CONTAINMENT:
            raise ContractError("descriptor containment requirement is invalid")
        if not isinstance(self.timeout_s, (int, float)) or isinstance(self.timeout_s, bool) or not 0 < self.timeout_s <= 300:
            raise ContractError("descriptor timeout must be within 0..300 seconds")
        if isinstance(self.max_retries, bool) or not isinstance(self.max_retries, int) or not 0 <= self.max_retries <= 2:
            raise ContractError("descriptor max_retries must be between 0 and 2")
        if any(not isinstance(capability, str) or not capability for capability in self.capabilities):
            raise ContractError("descriptor capabilities must be non-empty text")
        if tuple(sorted(set(self.capabilities))) != self.capabilities:
            raise ContractError("descriptor capabilities must be unique and sorted")

    @property
    def schema_digest(self) -> str:
        return digest_json({"parameters": self.parameters, "result": self.result})

    def model_projection(self) -> dict[str, Any]:
        return {
            "id": self.tool_id,
            "description": self.description,
            "parameters": self.parameters,
        }

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> "ToolDescriptor":
        if not isinstance(value, dict):
            raise ContractError("descriptor must be an object")
        expected = {
            "namespace", "tool_number", "tool_id", "version", "description", "parameters",
            "result", "capabilities", "risk", "approval_required", "containment", "timeout_s",
            "max_retries",
        }
        unknown = set(value) - expected
        if unknown:
            raise ContractError(f"descriptor has unsupported field(s): {sorted(unknown)!r}")
        required = {"namespace", "tool_number", "tool_id", "version", "description", "parameters", "result"}
        if set(value) & required != required:
            raise ContractError("descriptor is missing required fields")
        capabilities = value.get("capabilities", ())
        if not isinstance(capabilities, (list, tuple)):
            raise ContractError("descriptor capabilities must be a list")
        return cls(
            namespace=value["namespace"], tool_number=value["tool_number"], tool_id=value["tool_id"],
            version=value["version"], description=value["description"], parameters=value["parameters"],
            result=value["result"], capabilities=tuple(capabilities), risk=value.get("risk", "read"),
            approval_required=value.get("approval_required", False), containment=value.get("containment", "none"),
            timeout_s=value.get("timeout_s", 10.0), max_retries=value.get("max_retries", 0),
        )


@dataclass(frozen=True)
class ToolResult:
    """Validated tool output kept deliberately smaller than an engineering artifact."""

    output: dict[str, Any]
    artifacts: tuple[dict[str, Any], ...] = ()
    events: tuple[dict[str, Any], ...] = ()

    @classmethod
    def from_mapping(
        cls, value: Any, descriptor: ToolDescriptor, *, generation: str
    ) -> "ToolResult":
        if not isinstance(value, dict) or set(value) - {"output", "artifacts", "events"}:
            raise ContractError("tool result has an invalid envelope")
        output = value.get("output")
        validate_json(output, descriptor.result)
        artifacts = value.get("artifacts", [])
        events = value.get("events", [])
        if not isinstance(artifacts, list) or not isinstance(events, list):
            raise ContractError("tool artifacts and events must be lists")
        if len(artifacts) > 32 or len(events) > 64:
            raise ContractError("tool result exceeded artifact or event bounds")
        for artifact in artifacts:
            _validate_artifact_ref(artifact, generation=generation)
        for event in events:
            if not isinstance(event, dict) or set(event) - {"kind", "sha256"}:
                raise ContractError("tool event records must be bounded opaque references")
            if not isinstance(event.get("kind"), str) or not event["kind"]:
                raise ContractError("tool event kind is invalid")
            _validate_sha256(event.get("sha256"), "tool event")
        result = cls(output=output, artifacts=tuple(artifacts), events=tuple(events))
        if len(canonical_json(result.as_mapping()).encode("utf-8")) > 65_536:
            raise ContractError("tool result exceeded byte bound")
        return result

    def as_mapping(self) -> dict[str, Any]:
        return {"output": self.output, "artifacts": list(self.artifacts), "events": list(self.events)}


def _validate_sha256(value: Any, label: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value.casefold())
    ):
        raise ContractError(f"{label} must have a full SHA-256 digest")


def _validate_artifact_ref(value: Any, *, generation: str) -> None:
    """Admit only opaque artifact metadata—never a model-visible host path."""

    if not isinstance(value, dict) or set(value) != {
        "id", "kind", "media_type", "sha256", "size_bytes", "generation"
    }:
        raise ContractError("tool artifact must be an opaque artifact reference")
    if not isinstance(value["id"], str) or not _ARTIFACT_ID.fullmatch(value["id"]):
        raise ContractError("tool artifact ID is invalid")
    if not isinstance(value["kind"], str) or not _ARTIFACT_KIND.fullmatch(value["kind"]):
        raise ContractError("tool artifact kind is invalid")
    if not isinstance(value["media_type"], str) or not _MEDIA_TYPE.fullmatch(value["media_type"]):
        raise ContractError("tool artifact media type is invalid")
    if not isinstance(value["generation"], str) or not _GENERATION.fullmatch(value["generation"]):
        raise ContractError("tool artifact generation is invalid")
    if value["generation"] != generation:
        raise ContractError("tool artifact generation does not match the invocation")
    _validate_sha256(value["sha256"], "tool artifact")
    if (
        isinstance(value["size_bytes"], bool)
        or not isinstance(value["size_bytes"], int)
        or not 0 <= value["size_bytes"] <= 64 * 1024 * 1024
    ):
        raise ContractError("tool artifact size is invalid")
