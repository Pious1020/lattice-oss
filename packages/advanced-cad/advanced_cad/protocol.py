"""Versioned in-process protocol shared by advanced CAD tool providers."""

from __future__ import annotations

import dataclasses
import enum
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass, field
from typing import Any, Literal

PROTOCOL_NAMESPACE = "lattice.cad_tools.v1"
PROTOCOL_VERSION = 1

ToolStatus = Literal["success", "error", "not_evaluated"]


@dataclass(frozen=True, slots=True)
class ToolDescriptor:
    """Stable descriptor suitable for discovery without importing a CAD kernel."""

    tool_id: int
    name: str
    category: str
    capability_tier: Literal["exact", "approximate", "inspection_only"]
    input_schema: Mapping[str, Any]
    output_type: str
    notes: str
    namespace: str = PROTOCOL_NAMESPACE
    protocol_version: int = PROTOCOL_VERSION
    directly_testable: bool = True

    @property
    def canonical_id(self) -> str:
        return f"{self.namespace}:{self.tool_id}"

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass(frozen=True, slots=True)
class ToolRequest:
    tool_id: int
    arguments: Mapping[str, Any]
    request_id: str | None = None
    namespace: str = PROTOCOL_NAMESPACE
    protocol_version: int = PROTOCOL_VERSION

    def __post_init__(self) -> None:
        if self.namespace != PROTOCOL_NAMESPACE:
            raise ValueError(f"unsupported CAD tool namespace {self.namespace!r}")
        if self.protocol_version != PROTOCOL_VERSION:
            raise ValueError(f"unsupported CAD tool protocol version {self.protocol_version}")


@dataclass(slots=True)
class ExecutionContext:
    """Caller-owned typed object bindings for DAG execution."""

    objects: MutableMapping[str, Any] = field(default_factory=dict)

    def resolve(self, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        try:
            return self.objects[value]
        except KeyError as exc:
            raise KeyError(f"unbound CAD tool reference {value!r}") from exc

    def bind(self, identifier: str, value: Any) -> Any:
        if not identifier:
            raise ValueError("context binding identifier must not be empty")
        self.objects[identifier] = value
        return value


@dataclass(frozen=True, slots=True)
class ToolExecution:
    request: ToolRequest
    descriptor: ToolDescriptor
    status: ToolStatus
    result: Any = None
    evidence: Mapping[str, Any] = field(default_factory=dict)
    diagnostics: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.status == "success"

    def to_dict(self) -> dict[str, Any]:
        return {
            "namespace": self.request.namespace,
            "protocol_version": self.request.protocol_version,
            "request_id": self.request.request_id,
            "tool_id": self.request.tool_id,
            "descriptor": self.descriptor.to_dict(),
            "status": self.status,
            "result": jsonable(self.result),
            "evidence": jsonable(self.evidence),
            "diagnostics": self.diagnostics,
        }


class ToolExecutionError(RuntimeError):
    def __init__(self, execution: ToolExecution):
        self.execution = execution
        message = "; ".join(execution.diagnostics) or "CAD tool execution failed"
        super().__init__(message)


def jsonable(value: Any) -> Any:
    """Convert typed results to deterministic JSON-compatible evidence."""

    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(key): jsonable(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [jsonable(item) for item in value]
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return jsonable(value.to_dict())
    if dataclasses.is_dataclass(value):
        payload: dict[str, Any] = {}
        for item in dataclasses.fields(value):
            if item.name in {"solid", "brep"}:
                kernel_value = getattr(value, item.name)
                payload[item.name] = None if kernel_value is None else type(kernel_value).__name__
            else:
                payload[item.name] = jsonable(getattr(value, item.name))
        return payload
    if hasattr(value, "serialize") and callable(value.serialize):
        return {"serialized": value.serialize()}
    return {"python_type": f"{type(value).__module__}.{type(value).__qualname__}"}
