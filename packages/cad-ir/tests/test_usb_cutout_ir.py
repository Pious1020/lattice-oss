from cad_ir.model import BaseBox, Cutout, PartIR, Provenance, part_ir_from_json


def test_usb_c_cutout_round_trip_preserves_ir():
    ir = PartIR(
        part_id="part-usb-c-port",
        spec_id="spec-usb-c-port",
        name="usb-c cutout",
        frame="frm-port",
        features=[
            BaseBox(
                id="body",
                size_x_mm=40.0,
                size_y_mm=20.0,
                height_mm=10.0,
                wall_mm=2.0,
                floor_mm=2.0,
            ),
            Cutout(
                id="usb-c-cutout",
                provenance=Provenance(interface="ifc-usb-c"),
                wall="+x",
                center_u_mm=0.0,
                center_z_mm=5.0,
                width_mm=9.0,
                height_mm=3.5,
                corner_radius_mm=0.0,
            ),
        ],
        must_satisfy_interfaces=["ifc-usb-c"],
    )

    rebuilt = part_ir_from_json(ir.model_dump(mode="json"))

    assert rebuilt == ir
    cutout = rebuilt.features_of("cutout")[0]
    assert cutout.wall == "+x"
    assert cutout.width_mm == 9.0
    assert cutout.height_mm == 3.5
    assert cutout.corner_radius_mm == 0.0
    assert rebuilt.missing_realizations() == []
