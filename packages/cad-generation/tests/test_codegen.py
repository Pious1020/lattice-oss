from cad_generation import generate_script, ir_hash
from cad_ir import (
    BaseBox,
    BasePlate,
    Boss,
    Cutout,
    Hole,
    PartIR,
    Provenance,
)
from cad_ir.model import VentPattern, VentSlot


def plate_ir():
    return PartIR(
        part_id="cmp-plate", spec_id="spec-plate", name="plate", frame="local",
        must_satisfy_interfaces=["ifc-a"],
        features=[
            BasePlate(id="base", size_x_mm=50, size_y_mm=50, thickness_mm=4, corner_fillet_mm=3),
            Hole(id="hole-ifc-a-0", position=(15, 15), dia_mm=3.6,
                 provenance=Provenance(interface="ifc-a")),
            Hole(id="hole-ifc-a-1", position=(-15, 15), dia_mm=3.6,
                 provenance=Provenance(interface="ifc-a")),
        ],
    )


def enclosure_ir():
    return PartIR(
        part_id="cmp-enc", spec_id="spec-enc", name="enclosure base", frame="local",
        features=[
            BaseBox(id="base", size_x_mm=80, size_y_mm=60, height_mm=25, wall_mm=2.4, floor_mm=2.4),
            Boss(id="boss-0", position=(20, 15), od_mm=7, height_mm=5, bore_dia_mm=4.0),
            Cutout(id="cutout-usb", wall="+x", center_u_mm=0, center_z_mm=8,
                   width_mm=10, height_mm=4, provenance=Provenance(note="usb-c")),
        ],
    )


def vented_enclosure_ir():
    return PartIR(
        part_id="cmp-vent",
        spec_id="spec-vent",
        name="vented enclosure base",
        frame="local",
        features=[
            BaseBox(
                id="base",
                size_x_mm=80,
                size_y_mm=60,
                height_mm=25,
                wall_mm=2,
                floor_mm=2,
            ),
            VentPattern(
                id="vent-pattern-ifc-vent",
                wall="+y",
                count=3,
                slot_width_mm=8,
                slot_height_mm=2,
                spacing_mm=3,
                center_u_mm=0,
                center_z_mm=12,
                min_ligament_mm=2,
                target_open_area_mm2=48,
                provenance=Provenance(
                    interface="ifc-vent", requirement="req-vent"
                ),
                slots=[
                    VentSlot(
                        id=f"vent-slot-ifc-vent-{i}",
                        center_u_mm=center,
                        center_z_mm=12,
                        width_mm=8,
                        height_mm=2,
                    )
                    for i, center in enumerate((-11, 0, 11))
                ],
                protected_zones=[],
                keepout_evidence={
                    "method": "test_fixture_projection",
                    "selected_wall": "+y",
                    "evaluated_zone_ids": ["zone-not-reaching-wall"],
                    "zones_reaching_wall": [],
                    "collisions": [],
                    "status": "pass",
                },
            ),
        ],
    )


def test_codegen_deterministic():
    a, b = generate_script(plate_ir()), generate_script(plate_ir())
    assert a == b
    assert ir_hash(plate_ir()) in a
    assert "DO NOT EDIT" in a and "def build(params):" in a


def test_plate_script_structure():
    s = generate_script(plate_ir())
    assert ".box(50, 50, 4" in s
    assert ".fillet(3)" in s
    assert "(15, 15), (-15, 15)" in s and ".hole(3.6)" in s


def test_enclosure_script_structure():
    s = generate_script(enclosure_ir())
    assert ".box(80, 60, 25" in s          # outer
    assert ".box(75.2, 55.2, 22.6" in s    # inner cavity (2.4 walls/floor)
    assert ".circle(3.5).extrude(5)" in s  # boss
    assert ".circle(2).extrude(-7.4)" in s  # bore thru floor+boss
    assert ".box(7.2, 10, 4)" in s          # usb cutout through +x wall


def test_enclosure_script_preserves_wall_through_rounded_vertical_corners():
    rounded = PartIR(
        part_id="cmp-rounded-enc",
        spec_id="spec-rounded-enc",
        name="rounded enclosure base",
        frame="local",
        features=[
            BaseBox(
                id="base",
                size_x_mm=80,
                size_y_mm=60,
                height_mm=25,
                wall_mm=2,
                floor_mm=2,
                corner_fillet_mm=5,
            )
        ],
    )

    script = generate_script(rounded)

    assert "part = part.edges('|Z').fillet(5)" in script
    assert "cavity = cavity.edges('|Z').fillet(3)" in script
    assert "part = part.cut(cavity)" in script
    assert script.index("fillet(5)") < script.index("fillet(3)")


def test_vent_pattern_codegen_uses_materialized_slots_in_stable_id_order():
    script = generate_script(vented_enclosure_ir())

    slot_comments = [
        "# vent slot vent-slot-ifc-vent-0",
        "# vent slot vent-slot-ifc-vent-1",
        "# vent slot vent-slot-ifc-vent-2",
    ]
    assert all(comment in script for comment in slot_comments)
    assert [script.index(comment) for comment in slot_comments] == sorted(
        script.index(comment) for comment in slot_comments
    )
    assert script.count(".box(8, 6, 2)") == 3
    assert "origin=(-11, 30, 12)" in script
    assert "origin=(0, 30, 12)" in script
    assert "origin=(11, 30, 12)" in script
    assert script == generate_script(vented_enclosure_ir())
