import pytest
from cad_ir.model import BaseBox, PartIR, Provenance
from cad_ir.connectors import cutout_for_connector
from cad_ir.postconditions import derive_postconditions, probes_from_postconditions


def test_connector_cutout_postcondition_derivation():
    # 1. Create a BaseBox and a connector cutout for usb_c
    base = BaseBox(
        id="box-base",
        size_x_mm=50.0,
        size_y_mm=30.0,
        height_mm=15.0,
        wall_mm=2.0,
        floor_mm=2.0,
    )
    
    usb_c_cutout = cutout_for_connector(
        name="usb_c",
        wall="+x",
        center_u_mm=5.0,
        center_z_mm=7.5,
        feature_id="usb-c-port-feat",
        clearance_mm=0.6,
    )
    # Set provenance for interface tracking
    usb_c_cutout.provenance = Provenance(interface="ifc-usb-c")

    ir = PartIR(
        part_id="part-enclosure",
        spec_id="spec-enclosure",
        name="connector enclosure",
        frame="frm-enc",
        features=[base, usb_c_cutout],
        must_satisfy_interfaces=["ifc-usb-c"],
    )

    # 2. Derive postconditions
    postconds = derive_postconditions(ir)
    
    # We expect solid_valid for base box, plus cutout_open for the cutout
    assert len(postconds) == 2
    
    cutout_pc = next(pc for pc in postconds if pc["kind"] == "cutout_open")
    assert cutout_pc["feature"] == "usb-c-port-feat"
    assert cutout_pc["interface"] == "ifc-usb-c"
    assert cutout_pc["wall"] == "+x"
    assert cutout_pc["center_u_mm"] == pytest.approx(5.0)
    assert cutout_pc["center_z_mm"] == pytest.approx(7.5)
    # usb_c base: w=9.6, h=3.8. With 0.6 clearance per side: w = 9.6 + 1.2 = 10.8, h = 3.8 + 1.2 = 5.0
    assert cutout_pc["width_mm"] == pytest.approx(10.8)
    assert cutout_pc["height_mm"] == pytest.approx(5.0)

    # 3. Cutout probes cannot guess the enclosure wall geometry.
    with pytest.raises(ValueError, match="requires complete base_box wall geometry"):
        probes_from_postconditions(postconds)

    # 4. Translate to probes with base_box
    base_box_ref = {
        "size_x_mm": 50.0,
        "size_y_mm": 30.0,
        "height_mm": 15.0,
        "floor_mm": 2.0,
        "wall_mm": 2.0,
    }
    probes_with_base = probes_from_postconditions(postconds, base_box=base_box_ref)
    assert len(probes_with_base) == 1
    probe_with_ref = probes_with_base[0]
    assert probe_with_ref["id"] == "ifc-usb-c-0"
    assert probe_with_ref["kind"] == "cutout_open"
    assert probe_with_ref["wall"] == "+x"
    assert probe_with_ref["center_u_mm"] == pytest.approx(5.0)
    assert probe_with_ref["center_z_mm"] == pytest.approx(7.5)
    assert probe_with_ref["width_mm"] == pytest.approx(10.8)
    assert probe_with_ref["height_mm"] == pytest.approx(5.0)
    assert probe_with_ref["actual_width_mm"] == pytest.approx(10.8)
    assert probe_with_ref["actual_height_mm"] == pytest.approx(5.0)
    assert probe_with_ref["min_material_margin_mm"] == pytest.approx(2.0)
    assert probe_with_ref["wall_ref"] == base_box_ref


def test_multiple_connector_cutouts():
    base = BaseBox(
        id="box-base",
        size_x_mm=60.0,
        size_y_mm=40.0,
        height_mm=20.0,
        wall_mm=3.0,
        floor_mm=3.0,
    )
    
    usb_a_cutout = cutout_for_connector(
        name="usb_a",
        wall="-y",
        center_u_mm=-10.0,
        center_z_mm=10.0,
        feature_id="usb-a-feat",
        clearance_mm=0.5,
    )
    usb_a_cutout.provenance = Provenance(interface="ifc-usb-a")

    barrel_cutout = cutout_for_connector(
        name="barrel_5_5",
        wall="+y",
        center_u_mm=12.0,
        center_z_mm=8.0,
        feature_id="barrel-feat",
        clearance_mm=0.2,
    )
    barrel_cutout.provenance = Provenance(interface="ifc-barrel")

    ir = PartIR(
        part_id="part-multi",
        spec_id="spec-multi",
        name="multi connector",
        frame="frm-multi",
        features=[base, usb_a_cutout, barrel_cutout],
        must_satisfy_interfaces=["ifc-usb-a", "ifc-barrel"],
    )

    postconds = derive_postconditions(ir)
    cutout_pcs = [pc for pc in postconds if pc["kind"] == "cutout_open"]
    assert len(cutout_pcs) == 2

    # Verify usb_a postconditions
    # usb_a base: 13.5 x 6.0. Clearance: 0.5 -> w = 13.5 + 1.0 = 14.5, h = 6.0 + 1.0 = 7.0
    usb_pc = next(pc for pc in cutout_pcs if pc["feature"] == "usb-a-feat")
    assert usb_pc["wall"] == "-y"
    assert usb_pc["width_mm"] == pytest.approx(14.5)
    assert usb_pc["height_mm"] == pytest.approx(7.0)

    # Verify barrel postconditions
    # barrel_5_5 base: 6.2 x 6.2. Clearance: 0.2 -> w = 6.2 + 0.4 = 6.6, h = 6.6
    barrel_pc = next(pc for pc in cutout_pcs if pc["feature"] == "barrel-feat")
    assert barrel_pc["wall"] == "+y"
    assert barrel_pc["width_mm"] == pytest.approx(6.6)
    assert barrel_pc["height_mm"] == pytest.approx(6.6)

    # Verify probes are generated with correct distinct interface IDs
    probes = probes_from_postconditions(
        postconds,
        base_box={
            "size_x_mm": 60.0,
            "size_y_mm": 40.0,
            "height_mm": 20.0,
            "floor_mm": 3.0,
            "wall_mm": 3.0,
        },
    )
    probe_ids = {p["id"] for p in probes}
    assert "ifc-usb-a-0" in probe_ids
    assert "ifc-barrel-0" in probe_ids
