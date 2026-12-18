"""Tests for IR diffing and summarization."""

from cad_ir.model import PartIR, BasePlate, Hole
from cad_ir.ir_diff import diff_ir, summarize_ir_diff


def test_identical_ir():
    # Construct identical PartIRs
    base = BasePlate(
        id="base-1",
        size_x_mm=100.0,
        size_y_mm=100.0,
        thickness_mm=5.0,
    )
    hole = Hole(
        id="hole-1",
        position=(10.0, 20.0),
        dia_mm=5.0,
    )
    part_a = PartIR(
        part_id="part-1",
        spec_id="spec-1",
        name="Test Part",
        frame="world",
        features=[base, hole],
    )
    part_b = PartIR(
        part_id="part-1",
        spec_id="spec-1",
        name="Test Part",
        frame="world",
        features=[base, hole],
    )

    diff = diff_ir(part_a, part_b)
    assert diff["added_features"] == []
    assert diff["removed_features"] == []
    assert diff["changed_features"] == []
    assert diff["meta_changed"] == {}

    summary = summarize_ir_diff(diff)
    assert summary == ""


def test_hole_moved():
    base = BasePlate(
        id="base-1",
        size_x_mm=100.0,
        size_y_mm=100.0,
        thickness_mm=5.0,
    )
    hole_a = Hole(
        id="hole-1",
        position=(10.0, 20.0),
        dia_mm=5.0,
    )
    hole_b = Hole(
        id="hole-1",
        position=(15.0, 25.0),
        dia_mm=5.0,
    )
    part_a = PartIR(
        part_id="part-1",
        spec_id="spec-1",
        name="Test Part",
        frame="world",
        features=[base, hole_a],
    )
    part_b = PartIR(
        part_id="part-1",
        spec_id="spec-1",
        name="Test Part",
        frame="world",
        features=[base, hole_b],
    )

    diff = diff_ir(part_a, part_b)
    assert diff["added_features"] == []
    assert diff["removed_features"] == []
    assert len(diff["changed_features"]) == 1
    assert diff["changed_features"][0]["id"] == "hole-1"
    assert "position" in diff["changed_features"][0]["fields"]
    assert diff["changed_features"][0]["fields"]["position"]["old"] == (10.0, 20.0)
    assert diff["changed_features"][0]["fields"]["position"]["new"] == (15.0, 25.0)

    summary = summarize_ir_diff(diff)
    assert summary == "changed: hole-1 (position)"


def test_feature_dropped_and_added():
    base = BasePlate(
        id="base-1",
        size_x_mm=100.0,
        size_y_mm=100.0,
        thickness_mm=5.0,
    )
    hole_1 = Hole(
        id="hole-1",
        position=(10.0, 20.0),
        dia_mm=5.0,
    )
    hole_2 = Hole(
        id="hole-2",
        position=(30.0, 40.0),
        dia_mm=6.0,
    )
    part_a = PartIR(
        part_id="part-1",
        spec_id="spec-1",
        name="Test Part",
        frame="world",
        features=[base, hole_1],
    )
    part_b = PartIR(
        part_id="part-1",
        spec_id="spec-1",
        name="Test Part",
        frame="world",
        features=[base, hole_2],
    )

    diff = diff_ir(part_a, part_b)
    assert diff["added_features"] == ["hole-2"]
    assert diff["removed_features"] == ["hole-1"]
    assert diff["changed_features"] == []

    summary = summarize_ir_diff(diff)
    assert "added: hole-2" in summary
    assert "removed: hole-1" in summary


def test_param_change_on_base():
    base_a = BasePlate(
        id="base-1",
        size_x_mm=100.0,
        size_y_mm=100.0,
        thickness_mm=5.0,
    )
    base_b = BasePlate(
        id="base-1",
        size_x_mm=120.0,
        size_y_mm=100.0,
        thickness_mm=6.0,
    )
    part_a = PartIR(
        part_id="part-1",
        spec_id="spec-1",
        name="Test Part",
        frame="world",
        features=[base_a],
    )
    part_b = PartIR(
        part_id="part-1",
        spec_id="spec-1",
        name="Test Part",
        frame="world",
        features=[base_b],
    )

    diff = diff_ir(part_a, part_b)
    assert diff["added_features"] == []
    assert diff["removed_features"] == []
    assert len(diff["changed_features"]) == 1
    chg = diff["changed_features"][0]
    assert chg["id"] == "base-1"
    assert "size_x_mm" in chg["fields"]
    assert "thickness_mm" in chg["fields"]
    assert chg["fields"]["size_x_mm"]["old"] == 100.0
    assert chg["fields"]["size_x_mm"]["new"] == 120.0
    assert chg["fields"]["thickness_mm"]["old"] == 5.0
    assert chg["fields"]["thickness_mm"]["new"] == 6.0

    summary = summarize_ir_diff(diff)
    assert summary == "changed: base-1 (size_x_mm, thickness_mm)"


def test_meta_changed():
    base = BasePlate(
        id="base-1",
        size_x_mm=100.0,
        size_y_mm=100.0,
        thickness_mm=5.0,
    )
    part_a = PartIR(
        part_id="part-1",
        spec_id="spec-1",
        name="Test Part A",
        frame="world",
        features=[base],
        must_satisfy_interfaces=["ifc-1"],
    )
    part_b = PartIR(
        part_id="part-1",
        spec_id="spec-2",
        name="Test Part B",
        frame="world",
        features=[base],
        must_satisfy_interfaces=["ifc-2"],
    )

    diff = diff_ir(part_a, part_b)
    assert diff["added_features"] == []
    assert diff["removed_features"] == []
    assert diff["changed_features"] == []
    assert "spec_id" in diff["meta_changed"]
    assert "name" in diff["meta_changed"]
    assert "must_satisfy_interfaces" in diff["meta_changed"]
    assert diff["meta_changed"]["spec_id"]["old"] == "spec-1"
    assert diff["meta_changed"]["spec_id"]["new"] == "spec-2"
    assert diff["meta_changed"]["name"]["old"] == "Test Part A"
    assert diff["meta_changed"]["name"]["new"] == "Test Part B"
    assert diff["meta_changed"]["must_satisfy_interfaces"]["old"] == ["ifc-1"]
    assert diff["meta_changed"]["must_satisfy_interfaces"]["new"] == ["ifc-2"]

    summary = summarize_ir_diff(diff)
    assert summary == "meta: must_satisfy_interfaces, name, spec_id"
