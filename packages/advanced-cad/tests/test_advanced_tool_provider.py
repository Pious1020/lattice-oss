from __future__ import annotations

import pytest

from advanced_cad.freeform import Selection, form_sculpt
from advanced_cad.inspection import Body, PlaneFrame
from advanced_cad.provider import DESCRIPTORS, AdvancedCadProvider
from advanced_cad.protocol import ExecutionContext, ToolRequest
from advanced_cad.surfaces import patch_surface
from assembly_graph import (
    AssemblyKinematics,
    ComponentDefinition,
    JointDefinition,
    JointInterface,
    JointLimits,
)
from lattice.cad_tools.v1 import PROTOCOL_NAMESPACE, PROTOCOL_VERSION, provider


def _execution_case(tool_id: int):
    context = ExecutionContext()
    cage = form_sculpt(
        ((0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0)),
        ((0, 1, 2, 3),),
        subdivision_level=1,
    )
    patch = patch_surface(((0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0)))
    base = Body.box("base", (0, 0, 0), (10, 10, 10))
    overlap = Body.box("overlap", (9, 2, 2), (12, 8, 8))
    plane = PlaneFrame((0, 0, 5), (0, 0, 1), id="mid-plane")
    components = (ComponentDefinition("base"), ComponentDefinition("lid"))
    interfaces = (
        JointInterface("base-axis", "base"),
        JointInterface("lid-axis", "lid"),
    )
    joint = JointDefinition(
        "hinge",
        "base",
        "lid",
        "revolute",
        parent_interface="base-axis",
        child_interface="lid-axis",
        limits=JointLimits(0, 90),
    )
    assembly = AssemblyKinematics(components, (joint,), interfaces=interfaces)
    for identifier, value in {
        "form": cage,
        "surface-a": patch.surface,
        "surface-b": patch.surface,
        "base": base,
        "overlap": overlap,
        "plane": plane,
        "p1": (0, 0, 0),
        "p2": (10, 0, 0),
        "p3": (0, 10, 5),
        "assembly": assembly,
        "hinge-node": joint,
    }.items():
        context.bind(identifier, value)

    cases = {
        22: {
            "component_id": "handle",
            "cage": {
                "positions": ((0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0)),
                "faces": ((0, 1, 2, 3),),
            },
            "subdivision_level": 1,
            "symmetry": "none",
        },
        23: {
            "form_node_id": "form",
            "selection_ids": ["v0000"],
            "operation": "translate",
            "values": [0, 0, 1],
            "preserve_symmetry": True,
        },
        24: {
            "surface_node_id": "surface-a",
            "thickness_mm": 2,
            "direction": "two-sided",
        },
        25: {
            "boundary_refs": ["p1", "p2", "p3"],
            "continuity": "position",
        },
        26: {
            "surface_node_ids": ["surface-a", "surface-b"],
            "tolerance_mm": 1e-6,
        },
        27: {
            "component_a": "base",
            "component_b": "lid",
            "joint_type": "revolute",
            "interface_a": "base-axis",
            "interface_b": "lid-axis",
            "lower_limit": 0,
            "upper_limit": 90,
        },
        28: {
            "component_a": "base",
            "component_b": "lid",
            "joint_type": "rigid",
            "interface_a": "base-axis",
            "interface_b": "lid-axis",
            "preserve_current_placement": True,
        },
        29: {
            "assembly": "assembly",
            "joint_node_id": "hinge-node",
            "start": 0,
            "stop": 90,
            "samples": 3,
        },
        30: {
            "id": "contact-linkage",
            "component_pairs": [("base", "lid")],
            "excluded_pairs": [],
        },
        31: {
            "measurement": "distance",
            "references": [(0, 0, 0), (3, 4, 0)],
        },
        32: {
            "body_refs": ["base"],
            "plane_ref": "plane",
            "wall_distances": True,
        },
        33: {
            "component_refs": ["base", "overlap"],
            "include_contact_only": True,
        },
        34: {
            "method": "three_point",
            "references": ["p1", "p2", "p3"],
        },
        35: {
            "method": "two_points",
            "references": ["p1", "p2"],
        },
        36: {
            "method": "coordinates",
            "references": [],
            "coordinates_mm": (1, 2, 3),
        },
    }
    return cases[tool_id], context


@pytest.mark.parametrize("tool_id", range(22, 37))
def test_each_tool_id_has_a_descriptor_and_executes(tool_id: int) -> None:
    arguments, context = _execution_case(tool_id)
    descriptor = provider.describe(tool_id)

    execution = provider.execute(ToolRequest(tool_id, arguments, request_id=f"tool-{tool_id}"), context=context)

    assert descriptor.tool_id == tool_id
    assert descriptor.namespace == "lattice.cad_tools.v1"
    assert descriptor.directly_testable is True
    assert execution.status == "success", execution.diagnostics
    assert context.objects[f"tool-{tool_id}"] is execution.result
    assert execution.to_dict()["tool_id"] == tool_id


def test_provider_registry_is_exactly_tools_22_through_36() -> None:
    assert tuple(descriptor.tool_id for descriptor in DESCRIPTORS) == tuple(range(22, 37))
    assert PROTOCOL_NAMESPACE == "lattice.cad_tools.v1"
    assert PROTOCOL_VERSION == 1
    assert isinstance(provider, AdvancedCadProvider)


def test_unknown_tool_and_invalid_arguments_fail_closed() -> None:
    with pytest.raises(ValueError, match="expected IDs 22 through 36"):
        provider.describe(99)

    execution = provider.execute(36, {"method": "coordinates", "coordinates_mm": (1, 2)})

    assert execution.status == "error"
    assert "three coordinates" in execution.diagnostics[0]

    unknown = provider.execute(
        31,
        {
            "measurement": "distance",
            "references": [(0, 0, 0), (1, 0, 0)],
            "invented_argument": True,
        },
    )

    assert unknown.status == "error"
    assert "undeclared arguments" in unknown.diagnostics[0]


def test_planner_spellings_and_single_boundary_binding_execute() -> None:
    context = ExecutionContext(
        {
            "surface": patch_surface(
                ((0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0))
            ).surface,
            "boundary-loop": ((0, 0, 0), (5, 0, 0), (5, 5, 1), (0, 5, 0)),
        }
    )

    thickened = provider.execute(
        24,
        {
            "surface_node_id": "surface",
            "thickness_mm": 1.0,
            "direction": "two_sided",
        },
        context=context,
    )
    patched = provider.execute(
        25,
        {"boundary_refs": ["boundary-loop"], "continuity": "position"},
        context=context,
    )

    assert thickened.status == "success", thickened.diagnostics
    assert patched.status == "success", patched.diagnostics


def test_edit_form_low_level_selection_remains_directly_testable() -> None:
    cage = form_sculpt(
        ((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)),
        ((0, 1, 2, 3),),
    )
    context = ExecutionContext({"form": cage})

    result = provider.execute_or_raise(
        23,
        {
            "form_node_id": "form",
            "selection_ids": [Selection("vertex", ("v0000",)).ids[0]],
            "operation": "scale",
            "values": [2],
        },
        context=context,
    )

    assert result.applied
