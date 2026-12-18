from cad_ir.model import BasePlate, Boss, PartIR, Provenance, part_ir_from_json


def test_boss_model_round_trips_through_json():
    boss = Boss(
        id="boss-insert-0",
        provenance=Provenance(
            interface="ifc-insert",
            requirement="req-threaded-standoff",
            note="heat-set insert boss",
        ),
        position=(12.5, -4.0),
        od_mm=8.0,
        height_mm=6.0,
        bore_dia_mm=4.2,
        bore_depth=5.0,
    )

    restored = Boss.model_validate(boss.model_dump(mode="json"))

    assert restored == boss
    assert restored.provenance.note == "heat-set insert boss"
    assert restored.bore_dia_mm == 4.2
    assert restored.bore_depth == 5.0


def test_part_ir_preserves_insert_boss_metadata_round_trip():
    ir = PartIR(
        part_id="part-plate-0",
        spec_id="spec-plate-0",
        name="plate",
        frame="frm-plate",
        features=[
            BasePlate(
                id="base-plate-0",
                size_x_mm=40.0,
                size_y_mm=30.0,
                thickness_mm=4.0,
            ),
            Boss(
                id="boss-insert-0",
                provenance=Provenance(
                    interface="ifc-insert",
                    requirement="req-threaded-standoff",
                    note="heat-set insert boss",
                ),
                position=(12.5, -4.0),
                od_mm=8.0,
                height_mm=6.0,
                bore_dia_mm=4.2,
                bore_depth="thru",
            ),
        ],
    )

    restored = part_ir_from_json(ir.model_dump(mode="json"))
    restored_boss = restored.features_of("boss")[0]

    assert restored == ir
    assert restored_boss.provenance.interface == "ifc-insert"
    assert restored_boss.provenance.requirement == "req-threaded-standoff"
    assert restored_boss.provenance.note == "heat-set insert boss"
    assert restored_boss.bore_dia_mm == 4.2
    assert restored_boss.bore_depth == "thru"
