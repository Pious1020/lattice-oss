import pytest
from cad_ir.faults import Fault, apply_fault
from cad_ir.model import PartIR, BasePlate, BaseBox, Hole, Boss, Cutout, Provenance


def make_test_ir() -> PartIR:
    base_feat = BasePlate(
        id="base-plate-1",
        size_x_mm=100.0,
        size_y_mm=100.0,
        thickness_mm=5.0,
        provenance=Provenance(note="base plate"),
    )
    features = [
        base_feat,
        Hole(
            id="hole-1",
            position=(10.0, 10.0),
            dia_mm=3.0,
            provenance=Provenance(interface="ifc-1"),
        ),
        Hole(
            id="hole-2",
            position=(30.0, 10.0),
            dia_mm=3.0,
            provenance=Provenance(interface="ifc-1"),
        ),
        Hole(
            id="hole-other",
            position=(50.0, 50.0),
            dia_mm=4.0,
            provenance=Provenance(interface="ifc-other"),
        ),
        Boss(
            id="boss-1",
            position=(20.0, 20.0),
            od_mm=10.0,
            height_mm=8.0,
            provenance=Provenance(interface="ifc-1"),
        ),
        Boss(
            id="boss-other",
            position=(0.0, 0.0),
            od_mm=12.0,
            height_mm=8.0,
            provenance=Provenance(interface="ifc-other"),
        ),
        Cutout(
            id="cutout-1",
            wall="+x",
            center_u_mm=5.0,
            center_z_mm=2.5,
            width_mm=10.0,
            height_mm=5.0,
            provenance=Provenance(interface="ifc-cutout"),
        ),
    ]
    return PartIR(
        part_id="part-1",
        spec_id="spec-1",
        name="test-part",
        frame="world",
        features=features,
    )


def test_rotate_pattern():
    ir = make_test_ir()
    
    # 90 degrees CCW rotation of "ifc-1" interface pattern
    # Centroid of targets (hole-1, hole-2, boss-1):
    # cx = (10.0 + 30.0 + 20.0) / 3 = 20.0
    # cy = (10.0 + 10.0 + 20.0) / 3 = 13.333333333333334
    fault = Fault(kind="rotate_pattern", interface="ifc-1", angle_deg=90.0)
    broken = apply_fault(ir, fault)
    
    # Check that targets were rotated correctly about centroid
    features_by_id = {f.id: f for f in broken.features}
    
    # hole-1 (10, 10) rotated 90 deg CCW about (20, 13.3333) -> (23.3333, 3.3333)
    h1 = features_by_id["hole-1"]
    assert h1.position[0] == pytest.approx(23.333333)
    assert h1.position[1] == pytest.approx(3.333333)
    
    # hole-2 (30, 10) rotated 90 deg CCW -> (23.3333, 23.3333)
    h2 = features_by_id["hole-2"]
    assert h2.position[0] == pytest.approx(23.333333)
    assert h2.position[1] == pytest.approx(23.333333)
    
    # boss-1 (20, 20) rotated 90 deg CCW -> (13.3333, 13.3333)
    b1 = features_by_id["boss-1"]
    assert b1.position[0] == pytest.approx(13.333333)
    assert b1.position[1] == pytest.approx(13.333333)
    
    # Verify non-target features are untouched
    assert features_by_id["base-plate-1"] == ir.features[0]
    assert features_by_id["hole-other"] == ir.features[3]
    assert features_by_id["boss-other"] == ir.features[5]
    assert features_by_id["cutout-1"] == ir.features[6]


def test_oversize_boss():
    ir = make_test_ir()
    
    # Target "ifc-1" with custom scale
    fault = Fault(kind="oversize_boss", interface="ifc-1", scale=2.5)
    broken = apply_fault(ir, fault)
    
    features_by_id = {f.id: f for f in broken.features}
    assert features_by_id["boss-1"].od_mm == 25.0
    
    # Target "ifc-1" with default scale (1.5)
    fault_default = Fault(kind="oversize_boss", interface="ifc-1")
    broken_default = apply_fault(ir, fault_default)
    features_by_id_default = {f.id: f for f in broken_default.features}
    assert features_by_id_default["boss-1"].od_mm == 15.0
    
    # Verify non-target features are untouched
    for fid, feat in features_by_id.items():
        if fid != "boss-1":
            # find original feature
            orig = next(f for f in ir.features if f.id == fid)
            assert feat == orig


def test_shift_cutout():
    ir = make_test_ir()
    
    fault = Fault(kind="shift_cutout", interface="ifc-cutout", du_mm=4.5)
    broken = apply_fault(ir, fault)
    
    features_by_id = {f.id: f for f in broken.features}
    assert features_by_id["cutout-1"].center_u_mm == 9.5
    
    # Verify non-target features are untouched
    for fid, feat in features_by_id.items():
        if fid != "cutout-1":
            orig = next(f for f in ir.features if f.id == fid)
            assert feat == orig


def test_shrink_base_plate():
    ir = make_test_ir()
    
    # Shrink base plate with custom scale
    fault = Fault(kind="shrink_base", scale=0.75)
    broken = apply_fault(ir, fault)
    
    features_by_id = {f.id: f for f in broken.features}
    bp = features_by_id["base-plate-1"]
    assert bp.size_x_mm == 75.0
    assert bp.size_y_mm == 75.0
    
    # Verify all other features are completely untouched
    for fid, feat in features_by_id.items():
        if fid != "base-plate-1":
            orig = next(f for f in ir.features if f.id == fid)
            assert feat == orig


def test_shrink_base_box():
    # Construct base box IR
    base_feat = BaseBox(
        id="base-box-1",
        size_x_mm=100.0,
        size_y_mm=100.0,
        height_mm=20.0,
        wall_mm=2.0,
        floor_mm=2.0,
        provenance=Provenance(note="base box"),
    )
    ir = PartIR(
        part_id="part-1",
        spec_id="spec-1",
        name="test-part",
        frame="world",
        features=[base_feat],
    )
    
    # Shrink base box with default scale (0.9)
    fault = Fault(kind="shrink_base")
    broken = apply_fault(ir, fault)
    
    features_by_id = {f.id: f for f in broken.features}
    bbox = features_by_id["base-box-1"]
    assert bbox.size_x_mm == 90.0
    assert bbox.size_y_mm == 90.0
    assert bbox.height_mm == 20.0
    assert bbox.wall_mm == 2.0
    assert bbox.floor_mm == 2.0
