from __future__ import annotations

import copy

import pytest

from agent_orchestrator.adapter_intake import plan_adapter_plate_state
from design_state import (
    Component,
    DesignBrief,
    Interface,
    PartSpec,
    Project,
    Requirement,
)


PARAMS = {
    "plate_size_mm": 56.0,
    "plate_thickness_mm": 5.0,
    "source_pitch_mm": 31.0,
    "source_hole_dia_mm": 3.4,
    "target_pitch_mm": 20.0,
    "target_hole_dia_mm": 3.4,
    "center_bore_dia_mm": 12.0,
    "fillet_mm": 3.0,
}


def _brief(*, params=None, family="adapter_plate") -> DesignBrief:
    return DesignBrief(
        id="brf-adapter-unit",
        project="prj-adapter-unit",
        product_family=family,
        text="Join a source mount to a target mount with a printable adapter",
        params=copy.deepcopy(PARAMS if params is None else params),
    )


def test_adapter_planner_is_deterministic_canonical_and_consumes_every_parameter():
    first, first_stacks = plan_adapter_plate_state(_brief())
    second, second_stacks = plan_adapter_plate_state(_brief())

    assert [entity.model_dump(mode="json") for entity in first] == [
        entity.model_dump(mode="json") for entity in second
    ]
    assert first_stacks == second_stacks
    by_id = {entity.id: entity for entity in first}

    project = by_id["prj-adapter-unit"]
    assert isinstance(project, Project)
    assert project.job_class == "adapter_plate"
    assert project.title == _brief().text

    adapter = by_id["cmp-adapter"]
    assert isinstance(adapter, Component)
    assert adapter.kind == "generated"
    assert adapter.material == "PETG"
    assert adapter.interfaces == [
        "ifc-adapter-source-pattern",
        "ifc-adapter-target-pattern",
        "ifc-adapter-center-pilot",
    ]

    spec = by_id["spec-adapter"]
    assert isinstance(spec, PartSpec)
    assert spec.template == "plate"
    assert spec.parameters == {
        "size_mm": PARAMS["plate_size_mm"],
        "thickness_mm": PARAMS["plate_thickness_mm"],
        "fillet_mm": PARAMS["fillet_mm"],
    }
    assert spec.must_satisfy_interfaces == adapter.interfaces
    assert spec.envelope_bbox_mm.min == (-28.0, -28.0, -0.1)
    assert spec.envelope_bbox_mm.max == (28.0, 28.0, 5.1)

    source = by_id["ifc-adapter-source-pattern"]
    target = by_id["ifc-adapter-target-pattern"]
    pilot = by_id["ifc-adapter-center-pilot"]
    assert all(isinstance(item, Interface) for item in (source, target, pilot))
    assert source.spec["dx_mm"] == PARAMS["source_pitch_mm"]
    assert source.spec["hole_dia_mm"] == PARAMS["source_hole_dia_mm"]
    assert target.spec["dx_mm"] == PARAMS["target_pitch_mm"]
    assert target.spec["hole_dia_mm"] == PARAMS["target_hole_dia_mm"]
    assert pilot.spec["nx"] == pilot.spec["ny"] == 1
    assert pilot.spec["hole_dia_mm"] == PARAMS["center_bore_dia_mm"]

    requirements = [entity for entity in first if isinstance(entity, Requirement)]
    assert {requirement.id for requirement in requirements} == set(project.requirements)
    consumed = {
        parameter
        for requirement in requirements
        for parameter in requirement.params.get("provenance", {}).get("parameters", [])
    }
    assert consumed == set(PARAMS)
    assert set(first_stacks) == {"cmp-source-screws", "cmp-target-screws"}
    for fastener_id, stack in first_stacks.items():
        fastener = by_id[fastener_id].fastener
        assert fastener.joint_stack.layers_mm == stack.layers_mm
        assert (
            fastener.joint_stack.thread_engagement_target_mm
            == stack.thread_engagement_target_mm
        )


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda params: params.update({"unknown_mm": 1.0}), "unsupported"),
        (lambda params: params.update({"plate_size_mm": True}), "finite number"),
        (lambda params: params.update({"plate_size_mm": 40.0}), "plate edge"),
        (
            lambda params: params.update({"target_pitch_mm": 30.0}),
            "overlap",
        ),
    ],
)
def test_adapter_planner_rejects_unconsumed_or_unsafe_parameters(mutation, message):
    params = copy.deepcopy(PARAMS)
    mutation(params)

    with pytest.raises(ValueError, match=message):
        plan_adapter_plate_state(_brief(params=params))


def test_adapter_planner_rejects_the_default_enclosure_family():
    with pytest.raises(ValueError, match="product_family='adapter_plate'"):
        plan_adapter_plate_state(_brief(family="electronics_enclosure"))
