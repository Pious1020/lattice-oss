"""Tests for design-state integrity checks."""

from __future__ import annotations

import pytest

from design_state.models import (
    Component,
    FastenerSpec,
    Frame,
    Interface,
    Mate,
    MateSide,
    PartSpec,
)
from design_state.integrity import check_integrity


@pytest.fixture
def clean_camera_mount_entities():
    """Return a clean list of entities representing a camera mount assembly with no errors."""
    frm_world = Frame(id="frm-world", name="world")
    frm_plate = Frame(id="frm-plate", name="plate_frame", parent="frm-world")
    frm_camera = Frame(id="frm-camera", name="camera_frame", parent="frm-world")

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

    cmp_camera = Component(
        id="cmp-camera",
        name="camera",
        kind="reference",
        interfaces=["ifc-camera-mount"],
        frame="frm-camera",
    )
    ifc_camera_mount = Interface(
        id="ifc-camera-mount",
        component="cmp-camera",
        kind="boss_pattern",
        frame="frm-camera",
        stable_key="camera/mount",
    )

    mate_cam_to_plate = Mate(
        id="mate-cam-to-plate",
        kind="hole_pattern_align",
        a=MateSide(component="cmp-camera", interface="ifc-camera-mount"),
        b=MateSide(component="cmp-plate", interface="ifc-plate-mount"),
    )

    spec_plate = PartSpec(
        id="spec-plate",
        component="cmp-plate",
        description="plate to hold the camera",
        must_satisfy_interfaces=["ifc-plate-mount"],
    )

    fastener_spec = FastenerSpec(
        standard="ISO 7380",
        thread="M2.5",
        length_mm=8.0,
        through_interfaces=["ifc-plate-mount"],
    )
    cmp_screw = Component(
        id="cmp-screw",
        name="screw",
        kind="fastener",
        fastener=fastener_spec,
        interfaces=[],
        frame="frm-world",
    )

    return [
        frm_world,
        frm_plate,
        frm_camera,
        cmp_plate,
        ifc_plate_mount,
        cmp_camera,
        ifc_camera_mount,
        mate_cam_to_plate,
        spec_plate,
        cmp_screw,
    ]


def test_clean_fixture_has_no_issues(clean_camera_mount_entities):
    issues = check_integrity(clean_camera_mount_entities)
    assert issues == []


def test_missing_dependency(clean_camera_mount_entities):
    # Remove frm-world which is a dependency of frm-plate and frm-camera
    entities = [e for e in clean_camera_mount_entities if e.id != "frm-world"]
    issues = check_integrity(entities)
    assert len(issues) > 0
    # At least one issue should be about dependency missing
    dep_errors = [iss for iss in issues if iss["severity"] == "error"]
    assert any(iss["entity"] in ("frm-plate", "frm-camera") for iss in dep_errors)
    assert any("depends on non-existent" in iss["message"] for iss in dep_errors)


def test_part_spec_interface_consistency_missing(clean_camera_mount_entities):
    entities = list(clean_camera_mount_entities)
    # Modify spec-plate to reference a non-existent interface
    for idx, e in enumerate(entities):
        if e.id == "spec-plate":
            entities[idx] = e.model_copy(update={"must_satisfy_interfaces": ["ifc-non-existent"]})
    issues = check_integrity(entities)
    errors = [iss for iss in issues if iss["entity"] == "spec-plate" and iss["severity"] == "error"]
    assert len(errors) > 0
    assert any("references non-existent interface" in iss["message"] for iss in errors)


def test_part_spec_interface_consistency_mismatch(clean_camera_mount_entities):
    entities = list(clean_camera_mount_entities)
    # Modify spec-plate to reference an interface belonging to cmp-camera instead of cmp-plate
    for idx, e in enumerate(entities):
        if e.id == "spec-plate":
            entities[idx] = e.model_copy(update={"must_satisfy_interfaces": ["ifc-camera-mount"]})
    issues = check_integrity(entities)
    errors = [iss for iss in issues if iss["entity"] == "spec-plate" and iss["severity"] == "error"]
    assert len(errors) > 0
    assert any("but part spec is for component" in iss["message"] for iss in errors)


def test_fastener_through_interface_existence_missing(clean_camera_mount_entities):
    entities = list(clean_camera_mount_entities)
    # Modify fastener spec to have a non-existent through interface
    for idx, e in enumerate(entities):
        if e.id == "cmp-screw":
            new_fastener = e.fastener.model_copy(update={"through_interfaces": ["ifc-non-existent"]})
            entities[idx] = e.model_copy(update={"fastener": new_fastener})
    issues = check_integrity(entities)
    errors = [iss for iss in issues if iss["entity"] == "cmp-screw" and iss["severity"] == "error"]
    assert len(errors) > 0
    assert any("references non-existent through_interface" in iss["message"] for iss in errors)


def test_mate_side_interface_component_mismatch(clean_camera_mount_entities):
    entities = list(clean_camera_mount_entities)
    # Modify mate-cam-to-plate side b component to cmp-camera (mismatch with ifc-plate-mount)
    for idx, e in enumerate(entities):
        if e.id == "mate-cam-to-plate":
            new_b = e.b.model_copy(update={"component": "cmp-camera"})
            entities[idx] = e.model_copy(update={"b": new_b})
    issues = check_integrity(entities)
    errors = [iss for iss in issues if iss["entity"] == "mate-cam-to-plate" and iss["severity"] == "error"]
    assert len(errors) > 0
    assert any("but side component is" in iss["message"] for iss in errors)



def test_mate_side_interface_missing(clean_camera_mount_entities):
    entities = list(clean_camera_mount_entities)
    # Modify mate side to point to a non-existent interface
    for idx, e in enumerate(entities):
        if e.id == "mate-cam-to-plate":
            new_a = e.a.model_copy(update={"interface": "ifc-non-existent"})
            entities[idx] = e.model_copy(update={"a": new_a})
    issues = check_integrity(entities)
    errors = [iss for iss in issues if iss["entity"] == "mate-cam-to-plate" and iss["severity"] == "error"]
    assert len(errors) > 0
    assert any("references non-existent interface" in iss["message"] for iss in errors)


def test_component_interface_warning_missing(clean_camera_mount_entities):
    entities = list(clean_camera_mount_entities)
    # Modify cmp-plate interfaces list to include a non-existent interface
    for idx, e in enumerate(entities):
        if e.id == "cmp-plate":
            entities[idx] = e.model_copy(update={"interfaces": ["ifc-plate-mount", "ifc-non-existent"]})
    issues = check_integrity(entities)
    warnings = [iss for iss in issues if iss["entity"] == "cmp-plate" and iss["severity"] == "warn"]
    assert len(warnings) > 0
    assert any("contains non-existent interface" in iss["message"] for iss in warnings)


def test_component_interface_warning_no_point_back(clean_camera_mount_entities):
    entities = list(clean_camera_mount_entities)
    # Modify cmp-plate to reference ifc-camera-mount (points to cmp-camera, not cmp-plate)
    for idx, e in enumerate(entities):
        if e.id == "cmp-plate":
            entities[idx] = e.model_copy(update={"interfaces": ["ifc-camera-mount"]})
    issues = check_integrity(entities)
    warnings = [iss for iss in issues if iss["entity"] == "cmp-plate" and iss["severity"] == "warn"]
    assert len(warnings) > 0
    assert any("does not point back to component" in iss["message"] for iss in warnings)


def test_duplicate_ids(clean_camera_mount_entities):
    entities = list(clean_camera_mount_entities)
    # Duplicate cmp-camera component
    dup = Component(
        id="cmp-camera",
        name="camera_copy",
        kind="reference",
        interfaces=[],
        frame="frm-world",
    )
    entities.append(dup)
    issues = check_integrity(entities)
    errors = [iss for iss in issues if iss["entity"] == "cmp-camera" and iss["severity"] == "error"]
    assert len(errors) > 0
    assert any("Duplicate entity ID" in iss["message"] for iss in errors)
