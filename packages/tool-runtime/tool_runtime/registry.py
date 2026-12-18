"""Static, deterministic registration of trusted tool handlers."""

from __future__ import annotations

from importlib import metadata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .contracts import ContractError, NAMESPACE, ToolDescriptor

ToolHandler = Callable[[Any], dict[str, Any]]


@dataclass(frozen=True)
class RegisteredTool:
    descriptor: ToolDescriptor
    handler: ToolHandler


class ToolRegistry:
    """Trusted host-owned registry; no handler is ever derived from model text."""

    def __init__(self) -> None:
        self._by_id: dict[str, RegisteredTool] = {}
        self._versions: set[tuple[str, int, str]] = set()
        self._numbers: set[int] = set()

    def register(self, descriptor: ToolDescriptor, handler: ToolHandler) -> None:
        if not callable(handler):
            raise ContractError("tool handler must be a trusted callable")
        key = (descriptor.namespace, descriptor.tool_number, descriptor.version)
        if key in self._versions or descriptor.tool_id in self._by_id:
            raise ContractError("duplicate tool descriptor version or tool ID")
        if descriptor.tool_number in self._numbers:
            raise ContractError("duplicate active tool number")
        self._versions.add(key)
        self._numbers.add(descriptor.tool_number)
        self._by_id[descriptor.tool_id] = RegisteredTool(descriptor, handler)

    def discover(
        self,
        capabilities: Iterable[str] = (),
        *,
        relevant_tool_ids: Iterable[str] | None = None,
    ) -> tuple[ToolDescriptor, ...]:
        available = frozenset(capabilities)
        selected = None if relevant_tool_ids is None else frozenset(relevant_tool_ids)
        if selected is not None:
            unknown = selected - set(self._by_id)
            if unknown:
                raise ContractError("context requested an unknown registered tool")
        records = [
            item.descriptor
            for item in self._by_id.values()
            if selected is None or item.descriptor.tool_id in selected
            if set(item.descriptor.capabilities).issubset(available)
        ]
        return tuple(sorted(records, key=lambda item: (item.tool_number, item.version, item.tool_id)))

    def resolve(self, tool_id: str) -> RegisteredTool:
        try:
            return self._by_id[tool_id]
        except KeyError as exc:
            raise ContractError("unknown registered tool") from exc

    def descriptors(self) -> tuple[ToolDescriptor, ...]:
        """Return every admitted descriptor in universal numeric order."""

        return tuple(
            item.descriptor
            for item in sorted(
                self._by_id.values(),
                key=lambda item: (
                    item.descriptor.tool_number,
                    item.descriptor.version,
                    item.descriptor.tool_id,
                ),
            )
        )

    def model_descriptors(
        self,
        capabilities: Iterable[str] = (),
        *,
        relevant_tool_ids: Iterable[str] | None = None,
        max_descriptors: int = 16,
    ) -> list[dict[str, Any]]:
        if (
            isinstance(max_descriptors, bool)
            or not isinstance(max_descriptors, int)
            or not 1 <= max_descriptors <= 64
        ):
            raise ValueError("max_descriptors must be between 1 and 64")
        discovered = self.discover(
            capabilities,
            relevant_tool_ids=relevant_tool_ids,
        )
        if len(discovered) > max_descriptors:
            raise ContractError("context must narrow the model-visible tool subset")
        return [item.model_projection() for item in discovered]

    def capability_manifest(self, capabilities: Iterable[str] = ()) -> tuple[dict[str, Any], ...]:
        """List every tool without exposing its parameter schema to the model."""

        available = frozenset(capabilities)
        records = []
        for registered in sorted(
            self._by_id.values(),
            key=lambda item: (
                item.descriptor.tool_number,
                item.descriptor.version,
                item.descriptor.tool_id,
            ),
        ):
            descriptor = registered.descriptor
            records.append(
                {
                    "tool_number": descriptor.tool_number,
                    "tool_id": descriptor.tool_id,
                    "version": descriptor.version,
                    "required_capabilities": list(descriptor.capabilities),
                    "available": set(descriptor.capabilities).issubset(available),
                    "risk": descriptor.risk,
                    "approval_required": descriptor.approval_required,
                    "containment": descriptor.containment,
                }
            )
        return tuple(records)

    @classmethod
    def from_entry_points(
        cls,
        *,
        entry_points: Iterable[Any] | None = None,
        allowlist: Mapping[str, str] | None = None,
    ) -> "ToolRegistry":
        """Load trusted installed providers from ``lattice.cad_tools.v1``.

        Explicit ``entry_points`` are supplied by trusted host composition.
        Automatic discovery requires an exact host-owned ``name -> value``
        allowlist before importing any provider code. Each entry point must load a zero-argument provider returning exactly one
        :class:`RegisteredTool` (or a ``(ToolDescriptor, handler)`` pair). The
        registry sorts entry points before importing them and validates every
        descriptor before admitting its host-owned callable.
        """

        if entry_points is None:
            if not isinstance(allowlist, Mapping) or not allowlist:
                raise ContractError("automatic provider discovery requires a non-empty host allowlist")
            expected = dict(allowlist)
            if any(
                not isinstance(name, str)
                or not name
                or not isinstance(value, str)
                or not value
                for name, value in expected.items()
            ):
                raise ContractError("provider allowlist must contain non-empty name/value text")
            selected: list[Any] = []
            seen: set[str] = set()
            for candidate in metadata.entry_points(group=NAMESPACE):
                name = str(getattr(candidate, "name", ""))
                if name not in expected:
                    continue
                value = str(getattr(candidate, "value", ""))
                if value != expected[name] or name in seen:
                    raise ContractError("installed provider does not exactly match the host allowlist")
                seen.add(name)
                selected.append(candidate)
            if seen != set(expected):
                raise ContractError("an allowlisted provider is not installed")
            entry_points = selected
        registry = cls()
        ordered = sorted(
            entry_points,
            key=lambda item: (str(getattr(item, "name", "")), str(getattr(item, "value", ""))),
        )
        for entry_point in ordered:
            provider = entry_point.load()
            value = provider() if callable(provider) else provider
            if isinstance(value, RegisteredTool):
                registered = value
            elif isinstance(value, tuple) and len(value) == 2:
                descriptor, handler = value
                if isinstance(descriptor, dict):
                    descriptor = ToolDescriptor.from_mapping(descriptor)
                if not isinstance(descriptor, ToolDescriptor):
                    raise ContractError("entry-point provider returned an invalid descriptor")
                registered = RegisteredTool(descriptor, handler)
            else:
                raise ContractError("entry-point provider returned an invalid tool record")
            registry.register(registered.descriptor, registered.handler)
        return registry


def fixture_registry() -> ToolRegistry:
    """Hermetic universal-registry fixture used until all providers are present."""

    registry = ToolRegistry()
    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    for number in range(1, 46):
        descriptor = ToolDescriptor(
            namespace=NAMESPACE,
            tool_number=number,
            tool_id=f"fixture.tool.{number:03d}",
            version="1.0.0",
            description=f"Fixture descriptor for universal tool {number}",
            parameters=schema,
            result=schema,
        )
        registry.register(descriptor, lambda _arguments: {"output": {}})
    return registry
