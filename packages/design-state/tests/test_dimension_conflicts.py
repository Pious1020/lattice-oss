"""Focused tests for component/interface frame conflicts."""

from __future__ import annotations

import pytest

from design_state.integrity import check_integrity
from design_state.models import Component, Frame, Interface


@pytest.fixture
def clean_entities():
    frm_world = Frame(id="frm-world", name="world")
    frm_plate = Frame(id="frm-plate", name="plate_frame", parent="frm-world")

    cmp_plate = Component(
        id="cmp-plate",
        name="plate",
        kind="generated",
        interfaces=["ifc-plate-mount"],
        frame="frm-plate",
    )
    ifc_plate_mount = Interface(
        id="ifc-plate-mount",
        component="cmp-plate",
        kind="hole_pattern",
        frame="frm-plate",
        stable_key="plate/mount",
    )

    return [frm_world, frm_plate, cmp_plate, ifc_plate_mount]


def test_clean_entities_have_no_conflicts(clean_entities):
    assert check_integrity(clean_entities) == []


def test_component_interface_frame_conflict(clean_entities):
    entities = list(clean_entities)
    for idx, entity in enumerate(entities):
        if entity.id == "ifc-plate-mount":
            entities[idx] = entity.model_copy(update={"frame": "frm-world"})

    issues = check_integrity(entities)
    errors = [issue for issue in issues if issue["entity"] == "cmp-plate" and issue["severity"] == "error"]
    assert any("has frame 'frm-world', but component frame is 'frm-plate'" in issue["message"] for issue in errors)
