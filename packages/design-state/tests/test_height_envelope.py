from design_state import Interface, parse_entity


def test_component_height_envelope_interface_convention():
    interface = Interface(
        id="ifc-enclosure-height-envelope",
        component="cmp-enclosure",
        kind="connector_keepout",
        frame="frm-enclosure",
        stable_key="enclosure/height-envelope",
        spec={
            "height_mm": 42.0,
            "clearance_mm": 3.0,
            "scope": "component",
        },
    )

    assert interface.depends_on() == ["frm-enclosure"]
    assert interface.stable_key == "enclosure/height-envelope"
    assert interface.spec["height_mm"] == 42.0

    again = parse_entity(interface.model_dump())
    assert again == interface
