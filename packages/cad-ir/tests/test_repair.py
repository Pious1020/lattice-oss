import pytest
from design_state.models import Component, FastenerSpec, Interface, PartSpec
from cad_ir.repair import StateEdit, parse_suggested_fix, apply_state_edit

def test_parse_suggested_fix_screw_length():
    fst_spec = FastenerSpec(standard="ISO 7380", thread="M2", length_mm=6.0)
    fst_comp = Component(id="cmp-1", type="component", name="bolt", kind="fastener", fastener=fst_spec)
    
    edits = parse_suggested_fix(
        "use M2.5x8",
        {"fastener": "cmp-1"},
        {"cmp-1": fst_comp}
    )
    
    assert edits is not None
    assert len(edits) == 2
    assert edits[0] == StateEdit("cmp-1", "fastener.thread", "M2.5")
    assert edits[1] == StateEdit("cmp-1", "fastener.length_mm", 8.0)

def test_parse_suggested_fix_hole_dia():
    ifc = Interface(
        id="ifc-1", type="interface", component="cmp-2", kind="hole_pattern", frame="world", 
        stable_key="cmp-2/hole", spec={"hole_dia_mm": 2.5}
    )
    
    edits = parse_suggested_fix(
        "set hole_dia_mm to 2.9",
        {"interface": "ifc-1"},
        {"ifc-1": ifc}
    )
    
    assert edits is not None
    assert len(edits) == 1
    assert edits[0] == StateEdit("ifc-1", "spec.hole_dia_mm", 2.9)

def test_parse_suggested_fix_wall_thickness():
    part = PartSpec(
        id="spec-1", type="part_spec", component="cmp-1", description="test",
        must_satisfy_interfaces=[], parameters={"wall_thickness": 1.2, "other_thickness": 1.5, "length": 1.0}
    )
    
    edits = parse_suggested_fix(
        "increase to >= 1.6mm",
        {"part_spec": "spec-1"},
        {"spec-1": part}
    )
    
    assert edits is not None
    assert len(edits) == 2
    
    # check that both wall_thickness and other_thickness are raised
    paths = [e.field_path for e in edits]
    assert "parameters.wall_thickness" in paths
    assert "parameters.other_thickness" in paths
    assert all(e.new_value == 1.6 for e in edits)

def test_parse_suggested_fix_unknown():
    assert parse_suggested_fix("some unknown fix", {"fastener": "cmp-1"}, {}) is None

def test_apply_state_edit_pydantic():
    fst_spec = FastenerSpec(standard="ISO 7380", thread="M2", length_mm=6.0)
    fst_comp = Component(id="cmp-1", type="component", name="bolt", kind="fastener", fastener=fst_spec)
    
    new_comp = apply_state_edit(fst_comp, StateEdit("cmp-1", "fastener.length_mm", 8.0))
    
    # Check original wasn't mutated
    assert fst_comp.fastener.length_mm == 6.0
    
    # Check new has the right value
    assert new_comp.fastener.length_mm == 8.0

def test_apply_state_edit_dict():
    ifc = Interface(
        id="ifc-1", type="interface", component="cmp-2", kind="hole_pattern", frame="world", 
        stable_key="cmp-2/hole", spec={"hole_dia_mm": 2.5, "depth": 10.0}
    )
    
    new_ifc = apply_state_edit(ifc, StateEdit("ifc-1", "spec.hole_dia_mm", 2.9))
    
    # Original is not mutated
    assert ifc.spec["hole_dia_mm"] == 2.5
    
    # New is updated
    assert new_ifc.spec["hole_dia_mm"] == 2.9
    assert new_ifc.spec["depth"] == 10.0

def test_apply_state_edit_unknown_path():
    fst_spec = FastenerSpec(standard="ISO 7380", thread="M2", length_mm=6.0)
    fst_comp = Component(id="cmp-1", type="component", name="bolt", kind="fastener", fastener=fst_spec)
    
    with pytest.raises(ValueError):
        apply_state_edit(fst_comp, StateEdit("cmp-1", "fastener.unknown_field", 10))

    ifc = Interface(
        id="ifc-1", type="interface", component="cmp-2", kind="hole_pattern", frame="world", 
        stable_key="cmp-2/hole", spec={"hole_dia_mm": 2.5}
    )
    with pytest.raises(ValueError):
        apply_state_edit(ifc, StateEdit("ifc-1", "spec.unknown_key", 10))
