from design_state import Envelope, PartSpec, parse_entity


def test_enclosure_part_spec_parameters_are_accepted():
    part = PartSpec(
        id="spec-enclosure-base-a",
        component="cmp-enclosure-base-a",
        description="Lower enclosure shell",
        must_satisfy_interfaces=["ifc-enclosure-mounts"],
        template="enclosure_base",
        parameters={
            "wall_thickness_mm": 1.8,
            "clearance_mm": 0.25,
            "standoff_height_mm": 6.0,
            "lid_overlap_mm": 2.0,
            "corner_radius_mm": 3.0,
        },
        envelope_bbox_mm=Envelope(min=(0.0, 0.0, 0.0), max=(120.0, 80.0, 35.0)),
    )

    assert part.template == "enclosure_base"
    assert part.parameters["wall_thickness_mm"] == 1.8
    assert part.parameters["clearance_mm"] == 0.25
    assert part.envelope_bbox_mm.max == (120.0, 80.0, 35.0)


def test_enclosure_part_spec_round_trips_and_depends_on_interfaces():
    part = PartSpec(
        id="spec-enclosure-lid-a",
        component="cmp-enclosure-lid-a",
        description="Upper enclosure shell",
        must_satisfy_interfaces=["ifc-enclosure-seal", "ifc-enclosure-latch"],
        template="enclosure_lid",
        parameters={
            "wall_thickness_mm": 1.6,
            "gasket_groove_depth_mm": 0.8,
            "gasket_groove_width_mm": 1.2,
        },
    )

    again = parse_entity(part.model_dump())

    assert again == part
    assert set(part.depends_on()) == {"ifc-enclosure-seal", "ifc-enclosure-latch"}
