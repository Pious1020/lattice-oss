"""Deterministic discovery metadata for capability-driven engineering tools.

The execution runtime deliberately owns handlers.  This module only admits
static descriptors from installed entry points (or explicit trusted host
composition), so model text can never select a Python module or filesystem
path to import.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from hashlib import sha256
from importlib import metadata
from typing import Any, Iterable, Mapping


ENTRY_POINT_GROUP = "lattice.cad_tools.v1"
SUPPORTED_PROTOCOL_VERSION = 1

_ID = re.compile(r"^[a-z][a-z0-9_.-]{2,127}$")
_SEMVER = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_JSON_TYPES = {"array", "boolean", "integer", "null", "number", "object", "string"}
_RISK_ALIASES = {
    "read": "low",
    "analysis": "low",
    "inspection": "low",
    "inspection_only": "low",
    "low": "low",
    "construction": "moderate",
    "mutation": "moderate",
    "parametric_edit": "moderate",
    "moderate": "moderate",
    "kernel_geometry": "high",
    "manufacturing": "high",
    "high": "high",
    "critical": "critical",
}
_CANCELLATION = {"cooperative", "host_enforced", "unsupported"}
_SCHEMA_KEYS = {
    "$defs",
    "$id",
    "$ref",
    "$schema",
    "additionalProperties",
    "allOf",
    "anyOf",
    "const",
    "default",
    "dependentRequired",
    "description",
    "else",
    "enum",
    "exclusiveMaximum",
    "exclusiveMinimum",
    "format",
    "if",
    "items",
    "maxItems",
    "maxLength",
    "maxProperties",
    "maximum",
    "minItems",
    "minLength",
    "minProperties",
    "minimum",
    "multipleOf",
    "not",
    "oneOf",
    "pattern",
    "patternProperties",
    "prefixItems",
    "properties",
    "required",
    "then",
    "title",
    "type",
    "uniqueItems",
}


class ToolDiscoveryError(ValueError):
    """A provider or descriptor cannot be admitted safely."""


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ToolDiscoveryError("descriptor data must be strict JSON") from exc


def _strict_text(value: Any, label: str, *, limit: int = 2_000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ToolDiscoveryError(f"{label} must be bounded non-empty text")
    return value


def _string_tuple(value: Any, label: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise ToolDiscoveryError(f"{label} must be a list of strings")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise ToolDiscoveryError(f"{label} must contain non-empty strings")
    return tuple(sorted(set(value)))


def _validate_schema(schema: Any, path: str = "$") -> None:
    """Validate deterministic JSON-Schema structure without a runtime dependency.

    Providers currently use both a conservative schema subset and Draft 2020-12
    conditionals.  We validate the structure and canonical JSON for those known
    keywords; instance validation remains the bounded tool runtime's job.
    """

    if isinstance(schema, bool):
        return
    if not isinstance(schema, dict):
        raise ToolDiscoveryError(f"{path}: schema must be an object or boolean")
    unknown = set(schema) - _SCHEMA_KEYS
    if unknown:
        raise ToolDiscoveryError(f"{path}: unsupported schema keywords {sorted(unknown)!r}")
    _canonical_json(schema)

    declared_type = schema.get("type")
    if declared_type is not None:
        types = [declared_type] if isinstance(declared_type, str) else declared_type
        if (
            not isinstance(types, list)
            or not types
            or any(item not in _JSON_TYPES for item in types)
            or len(types) != len(set(types))
        ):
            raise ToolDiscoveryError(f"{path}: type declaration is malformed")

    properties = schema.get("properties")
    if properties is not None:
        if not isinstance(properties, dict) or any(not isinstance(key, str) for key in properties):
            raise ToolDiscoveryError(f"{path}: properties must be an object")
        for key, child in properties.items():
            _validate_schema(child, f"{path}.properties.{key}")
    required = schema.get("required")
    if required is not None and (
        not isinstance(required, list)
        or any(not isinstance(item, str) or not item for item in required)
        or len(required) != len(set(required))
    ):
        raise ToolDiscoveryError(f"{path}: required must contain unique field names")

    additional = schema.get("additionalProperties")
    if additional is not None and not isinstance(additional, (bool, dict)):
        raise ToolDiscoveryError(f"{path}: additionalProperties is malformed")
    if isinstance(additional, dict):
        _validate_schema(additional, f"{path}.additionalProperties")

    items = schema.get("items")
    if items is not None:
        _validate_schema(items, f"{path}.items")
    prefixes = schema.get("prefixItems")
    if prefixes is not None:
        if not isinstance(prefixes, list):
            raise ToolDiscoveryError(f"{path}: prefixItems must be a list")
        for index, child in enumerate(prefixes):
            _validate_schema(child, f"{path}.prefixItems[{index}]")

    for keyword in ("allOf", "anyOf", "oneOf"):
        branches = schema.get(keyword)
        if branches is None:
            continue
        if not isinstance(branches, list) or not branches:
            raise ToolDiscoveryError(f"{path}: {keyword} must be a non-empty list")
        for index, child in enumerate(branches):
            _validate_schema(child, f"{path}.{keyword}[{index}]")
    for keyword in ("if", "then", "else", "not"):
        if keyword in schema:
            _validate_schema(schema[keyword], f"{path}.{keyword}")

    definitions = schema.get("$defs")
    if definitions is not None:
        if not isinstance(definitions, dict):
            raise ToolDiscoveryError(f"{path}: $defs must be an object")
        for key, child in definitions.items():
            _validate_schema(child, f"{path}.$defs.{key}")
    patterns = schema.get("patternProperties")
    if patterns is not None:
        if not isinstance(patterns, dict):
            raise ToolDiscoveryError(f"{path}: patternProperties must be an object")
        for pattern, child in patterns.items():
            try:
                re.compile(pattern)
            except (TypeError, re.error) as exc:
                raise ToolDiscoveryError(f"{path}: invalid patternProperties expression") from exc
            _validate_schema(child, f"{path}.patternProperties.{pattern}")

    if "pattern" in schema:
        try:
            re.compile(schema["pattern"])
        except (TypeError, re.error) as exc:
            raise ToolDiscoveryError(f"{path}: invalid pattern expression") from exc
    if "enum" in schema and (not isinstance(schema["enum"], list) or not schema["enum"]):
        raise ToolDiscoveryError(f"{path}: enum must be a non-empty list")
    for keyword in (
        "exclusiveMaximum",
        "exclusiveMinimum",
        "maximum",
        "minimum",
        "multipleOf",
    ):
        value = schema.get(keyword)
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ToolDiscoveryError(f"{path}: {keyword} must be finite numeric")
    for keyword in (
        "maxItems",
        "maxLength",
        "maxProperties",
        "minItems",
        "minLength",
        "minProperties",
    ):
        value = schema.get(keyword)
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < 0
        ):
            raise ToolDiscoveryError(f"{path}: {keyword} must be a non-negative integer")


def _root_object_schema(schema: Any, label: str) -> dict[str, Any]:
    _validate_schema(schema, label)
    if not isinstance(schema, dict):
        raise ToolDiscoveryError(f"{label} must be an object schema")
    declared = schema.get("type")
    if declared != "object" and not (
        isinstance(declared, list) and "object" in declared
    ):
        raise ToolDiscoveryError(f"{label} must admit an object at its root")
    return json.loads(_canonical_json(schema))


@dataclass(frozen=True, slots=True)
class ProviderDescriptor:
    """Canonical orchestration metadata for one registered tool."""

    protocol_version: int
    provider_id: str
    tool_id: str
    version: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    category: str
    risk_class: str
    required_containment: str
    required_capabilities: tuple[str, ...]
    produced_artifact_types: tuple[str, ...]
    required_evidence: tuple[str, ...]
    timeout_seconds: float
    cancellation_behavior: str
    sequence: int | None = None
    approval_required: bool = False
    max_retries: int = 0

    def __post_init__(self) -> None:
        if (
            isinstance(self.protocol_version, bool)
            or not isinstance(self.protocol_version, int)
            or self.protocol_version != SUPPORTED_PROTOCOL_VERSION
        ):
            raise ToolDiscoveryError(
                f"unsupported tool protocol version {self.protocol_version!r}"
            )
        if not isinstance(self.provider_id, str) or not _ID.fullmatch(self.provider_id):
            raise ToolDiscoveryError("provider_id is invalid")
        if not isinstance(self.tool_id, str) or not _ID.fullmatch(self.tool_id):
            raise ToolDiscoveryError("tool_id is invalid")
        if not isinstance(self.version, str) or not _SEMVER.fullmatch(self.version):
            raise ToolDiscoveryError("tool version must be strict semantic version text")
        _strict_text(self.description, "description")
        _strict_text(self.category, "category", limit=128)
        risk = _RISK_ALIASES.get(self.risk_class)
        if risk is None:
            raise ToolDiscoveryError("risk_class is unsupported")
        object.__setattr__(self, "risk_class", risk)
        _strict_text(self.required_containment, "required_containment", limit=128)
        if self.cancellation_behavior not in _CANCELLATION:
            raise ToolDiscoveryError("cancellation_behavior is unsupported")
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not math.isfinite(self.timeout_seconds)
            or not 0 < self.timeout_seconds <= 600
        ):
            raise ToolDiscoveryError("timeout_seconds must be within 0..600")
        if self.sequence is not None and (
            isinstance(self.sequence, bool)
            or not isinstance(self.sequence, int)
            or self.sequence < 0
        ):
            raise ToolDiscoveryError("sequence must be a non-negative integer")
        if not isinstance(self.approval_required, bool):
            raise ToolDiscoveryError("approval_required must be boolean")
        if (
            isinstance(self.max_retries, bool)
            or not isinstance(self.max_retries, int)
            or not 0 <= self.max_retries <= 3
        ):
            raise ToolDiscoveryError("max_retries must be between 0 and 3")
        object.__setattr__(self, "required_capabilities", _string_tuple(
            self.required_capabilities, "required_capabilities"
        ))
        object.__setattr__(self, "produced_artifact_types", _string_tuple(
            self.produced_artifact_types, "produced_artifact_types"
        ))
        object.__setattr__(self, "required_evidence", _string_tuple(
            self.required_evidence, "required_evidence"
        ))
        object.__setattr__(self, "input_schema", _root_object_schema(
            self.input_schema, "input_schema"
        ))
        object.__setattr__(self, "output_schema", _root_object_schema(
            self.output_schema, "output_schema"
        ))

    @property
    def model_input_schema(self) -> dict[str, Any]:
        """Return only model-owned arguments, never a host lifecycle envelope."""

        properties = self.input_schema.get("properties", {})
        arguments = properties.get("arguments") if isinstance(properties, dict) else None
        if isinstance(arguments, dict) and arguments.get("type") == "object":
            return arguments
        return self.input_schema

    def model_projection(self) -> dict[str, Any]:
        return {
            "id": self.tool_id,
            "description": self.description,
            "parameters": self.model_input_schema,
        }

    def canonical_mapping(self) -> dict[str, Any]:
        return {
            "protocol_version": self.protocol_version,
            "provider_id": self.provider_id,
            "tool_id": self.tool_id,
            "version": self.version,
            "description": self.description,
            "input_schema": self.input_schema,
            "output_schema": self.output_schema,
            "category": self.category,
            "risk_class": self.risk_class,
            "required_containment": self.required_containment,
            "required_capabilities": list(self.required_capabilities),
            "produced_artifact_types": list(self.produced_artifact_types),
            "required_evidence": list(self.required_evidence),
            "timeout_seconds": self.timeout_seconds,
            "cancellation_behavior": self.cancellation_behavior,
            "sequence": self.sequence,
            "approval_required": self.approval_required,
            "max_retries": self.max_retries,
        }

    @classmethod
    def from_mapping(
        cls,
        value: Mapping[str, Any],
        *,
        legacy_aggregate: bool = False,
    ) -> "ProviderDescriptor":
        if not isinstance(value, Mapping):
            raise ToolDiscoveryError("provider descriptor must be a mapping")
        raw = dict(value)
        if legacy_aggregate:
            raw.setdefault("required_containment", "contained")
            raw.setdefault("timeout_seconds", 30.0)
            raw.setdefault("cancellation_behavior", "host_enforced")
            raw.setdefault("produced_artifact_types", raw.pop("artifact_types", ()))
            raw.setdefault("required_evidence", raw.pop("evidence_requirements", ()))
        required = {
            "protocol_version",
            "provider_id",
            "tool_id",
            "version",
            "description",
            "input_schema",
            "output_schema",
            "category",
            "risk_class",
            "required_containment",
            "required_capabilities",
            "produced_artifact_types",
            "required_evidence",
            "timeout_seconds",
            "cancellation_behavior",
        }
        optional = {"sequence", "approval_required", "max_retries"}
        missing = required - set(raw)
        unknown = set(raw) - required - optional
        if missing:
            raise ToolDiscoveryError(f"provider descriptor is missing {sorted(missing)!r}")
        if unknown:
            raise ToolDiscoveryError(f"provider descriptor has unknown fields {sorted(unknown)!r}")
        return cls(
            protocol_version=raw["protocol_version"],
            provider_id=raw["provider_id"],
            tool_id=raw["tool_id"],
            version=raw["version"],
            description=raw["description"],
            input_schema=raw["input_schema"],
            output_schema=raw["output_schema"],
            category=raw["category"],
            risk_class=raw["risk_class"],
            required_containment=raw["required_containment"],
            required_capabilities=raw["required_capabilities"],
            produced_artifact_types=raw["produced_artifact_types"],
            required_evidence=raw["required_evidence"],
            timeout_seconds=raw["timeout_seconds"],
            cancellation_behavior=raw["cancellation_behavior"],
            sequence=raw.get("sequence"),
            approval_required=raw.get("approval_required", False),
            max_retries=raw.get("max_retries", 0),
        )

    @classmethod
    def from_runtime_descriptor(
        cls, value: Any, *, provider_id: str
    ) -> "ProviderDescriptor":
        """Adapt Goal 8's narrower native descriptor without overclaiming outputs."""

        namespace = getattr(value, "namespace", None)
        if namespace != ENTRY_POINT_GROUP:
            raise ToolDiscoveryError("runtime descriptor namespace is incompatible")
        return cls(
            protocol_version=SUPPORTED_PROTOCOL_VERSION,
            provider_id=provider_id,
            tool_id=getattr(value, "tool_id", None),
            version=getattr(value, "version", None),
            description=getattr(value, "description", None),
            input_schema=getattr(value, "parameters", None),
            output_schema=getattr(value, "result", None),
            category=str(getattr(value, "risk", "registered_tool")),
            risk_class=str(getattr(value, "risk", "read")),
            required_containment=str(getattr(value, "containment", "none")),
            required_capabilities=tuple(getattr(value, "capabilities", ())),
            produced_artifact_types=(),
            required_evidence=(),
            timeout_seconds=float(getattr(value, "timeout_s", 10.0)),
            cancellation_behavior="cooperative",
            sequence=getattr(value, "tool_number", None),
            approval_required=bool(getattr(value, "approval_required", False)),
            max_retries=int(getattr(value, "max_retries", 0)),
        )


class CapabilityRegistry:
    """Canonical, model-safe view of every admitted provider capability."""

    def __init__(self, descriptors: Iterable[ProviderDescriptor]) -> None:
        records = list(descriptors)
        if not records:
            raise ToolDiscoveryError("at least one tool descriptor is required")
        tool_ids = [item.tool_id for item in records]
        if len(tool_ids) != len(set(tool_ids)):
            raise ToolDiscoveryError("duplicate tool IDs are not allowed")
        keys = [(item.provider_id, item.tool_id, item.version) for item in records]
        if len(keys) != len(set(keys)):
            raise ToolDiscoveryError("duplicate provider descriptor versions are not allowed")
        self._descriptors = tuple(sorted(records, key=self._sort_key))
        self._by_id = {item.tool_id: item for item in self._descriptors}
        payload = [item.canonical_mapping() for item in self._descriptors]
        self.fingerprint = sha256(_canonical_json(payload).encode("utf-8")).hexdigest()

    @staticmethod
    def _sort_key(item: ProviderDescriptor) -> tuple[str, int, str, str]:
        return (
            item.provider_id,
            item.sequence if item.sequence is not None else 1_000_000_000,
            item.tool_id,
            item.version,
        )

    def get(self, tool_id: str) -> ProviderDescriptor:
        try:
            return self._by_id[tool_id]
        except KeyError as exc:
            raise ToolDiscoveryError(f"unknown registered tool {tool_id!r}") from exc

    @property
    def descriptors(self) -> tuple[ProviderDescriptor, ...]:
        """Return the immutable canonical descriptor snapshot."""

        return self._descriptors

    def with_descriptors(
        self,
        descriptors: Iterable[ProviderDescriptor],
    ) -> "CapabilityRegistry":
        """Compose a validated project overlay without mutating the base registry."""

        additions = tuple(descriptors)
        if not additions:
            return self
        return CapabilityRegistry((*self._descriptors, *additions))

    def discover(
        self,
        capabilities: Iterable[str] = (),
        *,
        relevant_tool_ids: Iterable[str] | None = None,
        allow_research: bool = False,
    ) -> tuple[ProviderDescriptor, ...]:
        available = frozenset(capabilities)
        selected = None if relevant_tool_ids is None else frozenset(relevant_tool_ids)
        if selected is not None:
            unknown = selected - set(self._by_id)
            if unknown:
                raise ToolDiscoveryError(f"unknown relevant tool IDs {sorted(unknown)!r}")
        return tuple(
            item
            for item in self._descriptors
            if selected is None or item.tool_id in selected
            if set(item.required_capabilities).issubset(available)
            if allow_research
            or not (
                item.category.casefold().startswith("research")
                or "research.web" in item.required_capabilities
                or item.tool_id.casefold().startswith("web.")
                or item.tool_id.casefold().startswith("research.")
            )
        )

    def model_descriptors(
        self,
        capabilities: Iterable[str] = (),
        *,
        relevant_tool_ids: Iterable[str] | None = None,
        allow_research: bool = False,
        max_descriptors: int = 16,
    ) -> list[dict[str, Any]]:
        if (
            isinstance(max_descriptors, bool)
            or not isinstance(max_descriptors, int)
            or not 1 <= max_descriptors <= 64
        ):
            raise ValueError("max_descriptors must be between 1 and 64")
        selected = self.discover(
            capabilities,
            relevant_tool_ids=relevant_tool_ids,
            allow_research=allow_research,
        )
        if len(selected) > max_descriptors:
            raise ToolDiscoveryError("context must narrow the model-visible tool subset")
        return [item.model_projection() for item in selected]

    @classmethod
    def from_runtime_descriptors(
        cls,
        descriptors: Iterable[Any],
        *,
        provider_id: str = "lattice.tool-runtime",
    ) -> "CapabilityRegistry":
        return cls(
            ProviderDescriptor.from_runtime_descriptor(item, provider_id=provider_id)
            for item in descriptors
        )

    @classmethod
    def from_entry_points(
        cls,
        *,
        entry_points: Iterable[Any] | None = None,
        allowlist: Mapping[str, str] | None = None,
    ) -> "CapabilityRegistry":
        """Load installed providers only after trusted host selection."""

        if entry_points is None:
            if not isinstance(allowlist, Mapping) or not allowlist:
                raise ToolDiscoveryError(
                    "automatic provider discovery requires a non-empty host allowlist"
                )
            expected = dict(allowlist)
            if any(
                not isinstance(name, str)
                or not name
                or not isinstance(value, str)
                or not value
                for name, value in expected.items()
            ):
                raise ToolDiscoveryError("provider allowlist entries must be non-empty text")
            candidates: list[Any] = []
            seen: set[str] = set()
            for candidate in metadata.entry_points(group=ENTRY_POINT_GROUP):
                name = str(getattr(candidate, "name", ""))
                if name not in expected:
                    continue
                value = str(getattr(candidate, "value", ""))
                if value != expected[name] or name in seen:
                    raise ToolDiscoveryError(
                        "installed provider does not exactly match the host allowlist"
                    )
                candidates.append(candidate)
                seen.add(name)
            if seen != set(expected):
                raise ToolDiscoveryError("an allowlisted provider is not installed")
            entry_points = candidates

        admitted: list[ProviderDescriptor] = []
        ordered = sorted(
            entry_points,
            key=lambda item: (
                str(getattr(item, "name", "")),
                str(getattr(item, "value", "")),
            ),
        )
        for entry_point in ordered:
            loaded = entry_point.load()
            value = loaded() if callable(loaded) else loaded
            admitted.extend(_descriptors_from_provider(value, entry_point=entry_point))
        return cls(admitted)


def _descriptors_from_provider(value: Any, *, entry_point: Any) -> list[ProviderDescriptor]:
    descriptor_method = getattr(value, "descriptors", None)
    if callable(descriptor_method):
        raw_records = descriptor_method()
        if not isinstance(raw_records, (list, tuple)):
            raise ToolDiscoveryError(
                "aggregate providers must return a deterministic descriptor sequence"
            )
        descriptors = [
            item
            if isinstance(item, ProviderDescriptor)
            else ProviderDescriptor.from_mapping(item, legacy_aggregate=True)
            for item in raw_records
        ]
        keys = [
            (
                item.sequence if item.sequence is not None else 1_000_000_000,
                item.tool_id,
                item.version,
            )
            for item in descriptors
        ]
        if keys != sorted(keys):
            raise ToolDiscoveryError("provider returned nondeterministic registration order")
        return descriptors

    descriptor = getattr(value, "descriptor", None)
    handler = getattr(value, "handler", None)
    if descriptor is not None and callable(handler):
        provider_id = _entry_point_provider_id(entry_point)
        return [ProviderDescriptor.from_runtime_descriptor(descriptor, provider_id=provider_id)]
    if (
        isinstance(value, tuple)
        and len(value) == 2
        and callable(value[1])
    ):
        provider_id = _entry_point_provider_id(entry_point)
        descriptor = value[0]
        if isinstance(descriptor, Mapping):
            return [ProviderDescriptor.from_mapping(descriptor)]
        return [ProviderDescriptor.from_runtime_descriptor(descriptor, provider_id=provider_id)]
    if isinstance(value, ProviderDescriptor):
        return [value]
    raise ToolDiscoveryError("entry-point provider returned an unsupported registration")


def _entry_point_provider_id(entry_point: Any) -> str:
    name = str(getattr(entry_point, "name", "provider")).casefold()
    slug = re.sub(r"[^a-z0-9_.-]+", "-", name).strip("-.")
    candidate = f"entrypoint.{slug or 'provider'}"
    if not _ID.fullmatch(candidate):
        raise ToolDiscoveryError("entry-point name cannot form a stable provider ID")
    return candidate


__all__ = [
    "CapabilityRegistry",
    "ENTRY_POINT_GROUP",
    "ProviderDescriptor",
    "SUPPORTED_PROTOCOL_VERSION",
    "ToolDiscoveryError",
]
