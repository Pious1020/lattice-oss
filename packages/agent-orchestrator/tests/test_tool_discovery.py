from __future__ import annotations

from dataclasses import replace

import pytest

from agent_orchestrator.tool_discovery import (
    CapabilityRegistry,
    ProviderDescriptor,
    ToolDiscoveryError,
)


OBJECT_SCHEMA = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}


def _descriptor(
    tool_id: str = "geometry.make",
    *,
    provider_id: str = "provider.geometry",
    sequence: int = 1,
    category: str = "geometry",
    capabilities: tuple[str, ...] = (),
) -> ProviderDescriptor:
    return ProviderDescriptor(
        protocol_version=1,
        provider_id=provider_id,
        tool_id=tool_id,
        version="1.2.3",
        description=f"Execute {tool_id}",
        input_schema=OBJECT_SCHEMA,
        output_schema=OBJECT_SCHEMA,
        category=category,
        risk_class="mutation",
        required_containment="contained",
        required_capabilities=capabilities,
        produced_artifact_types=("step",),
        required_evidence=("validity",),
        timeout_seconds=12,
        cancellation_behavior="cooperative",
        sequence=sequence,
    )


class _EntryPoint:
    def __init__(self, name: str, value: str, provider):
        self.name = name
        self.value = value
        self._provider = provider
        self.loads = 0

    def load(self):
        self.loads += 1
        return self._provider


class _AggregateProvider:
    def __init__(self, descriptors):
        self._descriptors = descriptors

    def descriptors(self):
        return self._descriptors


def test_registry_is_order_independent_capability_filtered_and_research_gated():
    geometry = _descriptor(capabilities=("kernel",))
    research = _descriptor(
        "research.lookup",
        provider_id="provider.research",
        category="research",
    )
    first = CapabilityRegistry([research, geometry])
    second = CapabilityRegistry([geometry, research])

    assert first.fingerprint == second.fingerprint
    assert first.discover() == ()
    assert [item.tool_id for item in first.discover(("kernel",))] == ["geometry.make"]
    assert [
        item.tool_id for item in first.discover(("kernel",), allow_research=True)
    ] == ["geometry.make", "research.lookup"]


def test_registry_rejects_duplicate_ids_and_unknown_context_tools():
    with pytest.raises(ToolDiscoveryError, match="duplicate tool IDs"):
        CapabilityRegistry(
            [_descriptor(), _descriptor(provider_id="provider.another", sequence=2)]
        )
    registry = CapabilityRegistry([_descriptor()])
    with pytest.raises(ToolDiscoveryError, match="unknown relevant tool"):
        registry.discover(relevant_tool_ids=("geometry.unknown",))


def test_registry_composes_immutable_project_overlay() -> None:
    base = CapabilityRegistry([_descriptor()])
    acquired = _descriptor(
        "calculation.axial-stress",
        provider_id="lattice.project-capabilities",
        sequence=2,
        category="calculation",
    )

    composed = base.with_descriptors((acquired,))

    assert [item.tool_id for item in base.descriptors] == ["geometry.make"]
    assert [item.tool_id for item in composed.descriptors] == [
        "calculation.axial-stress",
        "geometry.make",
    ]
    assert composed.fingerprint != base.fingerprint
    assert base.with_descriptors(()) is base
    with pytest.raises(ToolDiscoveryError, match="duplicate tool IDs"):
        base.with_descriptors((_descriptor(sequence=9),))


def test_descriptor_rejects_protocol_semver_and_malformed_schemas():
    with pytest.raises(ToolDiscoveryError, match="protocol"):
        replace(_descriptor(), protocol_version=2)
    with pytest.raises(ToolDiscoveryError, match="semantic"):
        replace(_descriptor(), version="latest")
    with pytest.raises(ToolDiscoveryError, match="unsupported schema keywords"):
        replace(
            _descriptor(),
            input_schema={"type": "object", "execute_python": True},
        )
    with pytest.raises(ToolDiscoveryError, match="required"):
        replace(
            _descriptor(),
            output_schema={"type": "object", "required": ["x", "x"]},
        )


def test_model_projection_removes_host_owned_provider_envelope():
    descriptor = replace(
        _descriptor(),
        input_schema={
            "type": "object",
            "properties": {
                "arguments": {
                    "type": "object",
                    "properties": {"diameter": {"type": "number"}},
                    "required": ["diameter"],
                    "additionalProperties": False,
                },
                "workspace": {"type": "string"},
                "generation": {"type": "string"},
            },
            "required": ["arguments", "workspace", "generation"],
            "additionalProperties": False,
        },
    )

    projected = descriptor.model_projection()
    assert set(projected["parameters"]["properties"]) == {"diameter"}
    assert "workspace" not in projected["parameters"]["properties"]


def test_entry_point_loading_is_allowlisted_sorted_and_accepts_aggregate_contract(
    monkeypatch,
):
    descriptor_a = _descriptor("geometry.alpha", sequence=1)
    descriptor_b = _descriptor("geometry.beta", sequence=2)
    aggregate = _AggregateProvider(
        tuple(item.canonical_mapping() for item in (descriptor_a, descriptor_b))
    )
    entry = _EntryPoint("feature_kernel", "provider:create", lambda: aggregate)
    ignored = _EntryPoint("untrusted", "other:create", lambda: aggregate)
    monkeypatch.setattr(
        "agent_orchestrator.tool_discovery.metadata.entry_points",
        lambda **_kwargs: [ignored, entry],
    )

    registry = CapabilityRegistry.from_entry_points(
        allowlist={"feature_kernel": "provider:create"}
    )

    assert [item.tool_id for item in registry.discover()] == [
        "geometry.alpha",
        "geometry.beta",
    ]
    assert entry.loads == 1
    assert ignored.loads == 0


def test_entry_point_loading_rejects_nondeterministic_provider_order():
    first = _descriptor("geometry.alpha", sequence=1)
    second = _descriptor("geometry.beta", sequence=2)
    provider = _AggregateProvider(
        tuple(item.canonical_mapping() for item in (second, first))
    )
    entry = _EntryPoint("feature_kernel", "provider:create", lambda: provider)

    with pytest.raises(ToolDiscoveryError, match="nondeterministic"):
        CapabilityRegistry.from_entry_points(entry_points=[entry])


def test_strict_mapping_requires_containment_timeout_and_cancellation_contract():
    mapping = _descriptor().canonical_mapping()
    del mapping["cancellation_behavior"]
    with pytest.raises(ToolDiscoveryError, match="missing"):
        ProviderDescriptor.from_mapping(mapping)


def test_model_descriptor_bound_fails_closed_instead_of_truncating():
    registry = CapabilityRegistry(
        [_descriptor(f"geometry.tool-{index}", sequence=index) for index in range(1, 4)]
    )
    with pytest.raises(ToolDiscoveryError, match="narrow"):
        registry.model_descriptors(max_descriptors=2)
