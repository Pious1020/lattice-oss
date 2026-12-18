"""Tests for design_state.templates (generic project state builders)."""

from assembly_graph.mates import solve_assembly
from bom.fasteners import JointStack
from design_state.integrity import check_integrity
from design_state.models import Interface, Mate
from design_state.templates import adapter_plate_template, camera_mount_template

NEMA_PATTERN = {
    "nx": 2, "ny": 2, "dx": 31.0, "dy": 31.0, "hole_dia_mm": 3.0, "thread": "M3",
    "engage_mm": 4.5,
}
CAM_PATTERN = {"nx": 2, "ny": 2, "dx": 30.0, "dy": 30.0, "hole_dia_mm": 2.7, "thread": "M2.5"}


def test_adapter_plate_template_integrity():
    entities, stacks = adapter_plate_template(
        "prj-nema-cam-01", NEMA_PATTERN, CAM_PATTERN,
        plate_size_mm=50.0, thickness_mm=5.0, center_bore_dia_mm=22.2,
    )
    errors = [i for i in check_integrity(entities) if i["severity"] == "error"]
    assert errors == []
    assert isinstance(stacks, dict) and stacks
    assert all(isinstance(s, JointStack) for s in stacks.values())


def test_adapter_plate_template_mate_solvable():
    entities, _ = adapter_plate_template(
        "prj-nema-cam-01", NEMA_PATTERN, CAM_PATTERN, plate_size_mm=50.0, thickness_mm=5.0,
    )
    mates = [e for e in entities if isinstance(e, Mate)]
    interfaces = {e.id: e for e in entities if isinstance(e, Interface)}
    poses = solve_assembly(mates, interfaces, root_component="cmp-nema-cam-01-a")
    assert set(poses) == {"cmp-nema-cam-01-a", "cmp-nema-cam-01-plate", "cmp-nema-cam-01-b"}


def test_adapter_plate_template_line_pattern_variant():
    line_pattern = {
        "n": 2, "pitch": 40.0, "axis": "y", "hole_dia_mm": 4.5, "thread": "M4", "engage_mm": 6.0,
    }
    entities, stacks = adapter_plate_template(
        "prj-line-test", line_pattern, CAM_PATTERN, plate_size_mm=60.0, thickness_mm=6.0,
    )
    assert check_integrity(entities) == []
    assert len(stacks) == 2


def test_camera_mount_template_integrity():
    entities, stacks = camera_mount_template("prj-cam-mount-01", standoff_mm=15.0)
    errors = [i for i in check_integrity(entities) if i["severity"] == "error"]
    assert errors == []
    assert stacks

    mates = [e for e in entities if isinstance(e, Mate)]
    interfaces = {e.id: e for e in entities if isinstance(e, Interface)}
    poses = solve_assembly(mates, interfaces, root_component="cmp-cam-mount-01-plate")
    assert set(poses) == {"cmp-cam-mount-01-plate", "cmp-cam-mount-01-cam"}


def test_camera_mount_template_default_cam_key():
    entities, _ = camera_mount_template("prj-cam-default")
    errors = [i for i in check_integrity(entities) if i["severity"] == "error"]
    assert errors == []
