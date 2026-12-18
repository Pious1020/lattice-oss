"""Goal-3 sentinel aggregation plus the real Goal-8 engineering descriptors."""

from __future__ import annotations

import pytest

from engineering_workspaces.provider import (
    EngineeringCapabilityUnavailable,
    build_engineering_tools,
    engineering_descriptors,
)
from tool_runtime.contracts import NAMESPACE, ToolDescriptor
from tool_runtime.registry import ToolRegistry


_EMPTY = {"type": "object", "properties": {}, "additionalProperties": False}


class _RenderFixture:
    def handle(self, _invocation):
        return {"output": {}}


class _CamFixture:
    def planning_handler(self, _tool_id):
        return lambda _invocation: {"output": {}}

    def simulate_handler(self, _invocation):
        return {"output": {}}


def test_engineering_provider_is_exactly_tools_37_through_45() -> None:
    descriptors = engineering_descriptors()

    assert [item.tool_number for item in descriptors] == list(range(37, 46))
    assert [item.version for item in descriptors] == ["1.0.0"] * 9
    assert len({item.tool_id for item in descriptors}) == 9


def test_unavailable_solver_handler_is_a_rejecting_capability_sentinel() -> None:
    records = build_engineering_tools(
        render_service=_RenderFixture(),  # type: ignore[arg-type]
        cam_service=_CamFixture(),  # type: ignore[arg-type]
    )

    assert [item.descriptor.tool_number for item in records] == list(range(37, 46))
    with pytest.raises(EngineeringCapabilityUnavailable, match="Gmsh"):
        records[0].handler({})


def test_goal_3_sentinel_registry_has_one_versioned_descriptor_for_tools_1_to_45() -> None:
    registry = ToolRegistry()
    for number in range(1, 37):
        registry.register(
            ToolDescriptor(
                namespace=NAMESPACE,
                tool_number=number,
                tool_id=f"goal3.fixture.tool.{number:03d}",
                version="1.0.0",
                description=f"Goal-3 sentinel fixture descriptor for tool {number}",
                parameters=_EMPTY,
                result=_EMPTY,
            ),
            lambda _invocation: {"output": {}},
        )
    for descriptor in engineering_descriptors():
        registry.register(descriptor, lambda _invocation: {"output": {}})

    descriptors = registry.discover(
        {
            "cam.neutral_planning",
            "cam.voxel_simulation",
            "fea.gmsh_calculix",
            "render.technical",
        }
    )
    assert [item.tool_number for item in descriptors] == list(range(1, 46))
    assert len({(item.tool_number, item.version) for item in descriptors}) == 45
