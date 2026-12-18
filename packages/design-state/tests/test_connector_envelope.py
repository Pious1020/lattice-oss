import pytest

from design_state import Interface, parse_entity


def test_connector_plug_envelope_interface_round_trip():
    iface = Interface(
        id="ifc-usbc-plug-envelope",
        component="cmp-panel",
        kind="connector_keepout",
        frame="frm-panel",
        stable_key="panel-usbc/plug-envelope",
        spec={
            "connector": {
                "standard": "USB-C",
                "role": "receptacle",
            },
            "plug_envelope_mm": {
                "min": (-4.25, -2.45, -1.6),
                "max": (4.25, 2.45, 1.6),
            },
        },
        mates_with_kinds=["connector_plug"],
    )

    again = parse_entity(iface.model_dump())
    assert again == iface
    assert again.depends_on() == ["frm-panel"]
    assert again.spec["plug_envelope_mm"]["max"] == pytest.approx((4.25, 2.45, 1.6))
