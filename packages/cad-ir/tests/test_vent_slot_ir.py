import pytest
from common.errors import GenerationError
from design_state import Interface, PartSpec
from pydantic import ValidationError

from cad_ir.builders import build_part_ir
from cad_ir.model import (
    Cutout,
    Provenance,
    VentPattern,
    VentSlot,
    part_ir_from_json,
)
from cad_ir.postconditions import derive_postconditions, probes_from_postconditions


def _spec() -> PartSpec:
    return PartSpec(
        id="spec-vent-box",
        component="part-vent-box",
        description="vented enclosure",
        must_satisfy_interfaces=["ifc-vent-slot"],
        parameters={
            "template": "enclosure_base",
            "size_x_mm": 80.0,
            "size_y_mm": 60.0,
            "height_mm": 30.0,
            "wall_mm": 2.0,
            "floor_mm": 2.0,
        },
        process="FDM",
    )


def _interface(**overrides) -> Interface:
    spec = {
        "pattern_kind": "vent_slots",
        "wall": "+y",
        "count": 3,
        "slot_width_mm": 8.0,
        "slot_height_mm": 2.0,
        "spacing_mm": 3.0,
        "center_u_mm": 0.0,
        "center_z_mm": 16.0,
        "min_ligament_mm": 2.0,
        "target_open_area_mm2": 48.0,
        "slots": [
            {
                "id": f"vent-slot-ifc-vent-slot-{index}",
                "center_u_mm": center,
                "center_z_mm": 16.0,
                "width_mm": 8.0,
                "height_mm": 2.0,
                "corner_radius_mm": 0.0,
            }
            for index, center in enumerate((-11.0, 0.0, 11.0))
        ],
        "protected_zones": [
            {
                "id": "zone-usb-buffer",
                "center_u_mm": 27.0,
                "center_z_mm": 12.0,
                "width_mm": 4.0,
                "height_mm": 4.0,
                "require_material": True,
                "note": "USB-C separation material",
            }
        ],
        "keepout_evidence": {
            "method": "test_fixture_projection",
            "selected_wall": "+y",
            "evaluated_zone_ids": ["zone-usb-buffer"],
            "zones_reaching_wall": ["zone-usb-buffer"],
            "collisions": [],
            "status": "pass",
        },
        "requirement": "req-ventilation",
    }
    spec.update(overrides)
    return Interface(
        id="ifc-vent-slot",
        component="part-vent-box",
        kind="slot",
        frame="frm-box",
        stable_key="enclosure/ventilation",
        spec=spec,
    )


def test_vent_pattern_builder_materializes_stable_slots_and_provenance():
    ir = build_part_ir(_spec(), {"ifc-vent-slot": _interface()})

    pattern = ir.features_of("vent_pattern")[0]
    assert isinstance(pattern, VentPattern)
    assert pattern.id == "vent-pattern-ifc-vent-slot"
    assert pattern.provenance == Provenance(
        interface="ifc-vent-slot", requirement="req-ventilation"
    )
    assert [slot.id for slot in pattern.slots] == [
        "vent-slot-ifc-vent-slot-0",
        "vent-slot-ifc-vent-slot-1",
        "vent-slot-ifc-vent-slot-2",
    ]
    assert [slot.center_u_mm for slot in pattern.slots] == pytest.approx(
        [-11.0, 0.0, 11.0]
    )
    assert all(slot.center_z_mm == 16.0 for slot in pattern.slots)
    assert ir.interface_realizations()["ifc-vent-slot"] == [pattern.id]


def test_vent_pattern_round_trips_and_derives_one_complete_probe():
    ir = build_part_ir(_spec(), {"ifc-vent-slot": _interface()})
    reloaded = part_ir_from_json(ir.model_dump(mode="json"))
    assert reloaded == ir

    postconditions = derive_postconditions(reloaded)
    vent_pc = next(pc for pc in postconditions if pc["kind"] == "vent_pattern_open")
    assert vent_pc["requirement"] == "req-ventilation"
    assert vent_pc["count"] == 3
    assert [slot["id"] for slot in vent_pc["slots"]] == [
        "vent-slot-ifc-vent-slot-0",
        "vent-slot-ifc-vent-slot-1",
        "vent-slot-ifc-vent-slot-2",
    ]
    assert vent_pc["corner_radius_mm"] == 0.0

    wall_ref = {
        "size_x_mm": 80.0,
        "size_y_mm": 60.0,
        "height_mm": 30.0,
        "floor_mm": 2.0,
        "wall_mm": 2.0,
        "rim_bottom_z_mm": 28.0,
    }
    probes = probes_from_postconditions(postconditions, base_box=wall_ref)
    vent_probe = next(probe for probe in probes if probe["kind"] == "vent_pattern")
    assert vent_probe["id"] == "ifc-vent-slot-0"
    assert vent_probe["wall_ref"] == wall_ref
    assert vent_probe["target_open_area_mm2"] == 48.0
    assert vent_probe["protected_zones"][0]["id"] == "zone-usb-buffer"


def test_vent_pattern_builder_fails_closed_on_missing_structured_fact():
    interface = _interface()
    del interface.spec["protected_zones"]

    with pytest.raises(GenerationError, match="protected_zones"):
        build_part_ir(_spec(), {"ifc-vent-slot": interface})


def test_nonzero_cutout_corner_radius_is_rejected():
    with pytest.raises(ValidationError, match="corner_radius_mm"):
        Cutout(
            id="cutout-rounded",
            wall="+x",
            center_u_mm=0.0,
            center_z_mm=10.0,
            width_mm=9.6,
            height_mm=3.8,
            corner_radius_mm=1.0,
        )


def test_nonzero_vent_pattern_corner_radius_is_rejected():
    with pytest.raises(ValidationError, match="corner_radius_mm"):
        VentPattern(
            id="vent-rounded",
            wall="+y",
            count=1,
            slot_width_mm=8.0,
            slot_height_mm=2.0,
            spacing_mm=2.0,
            center_u_mm=0.0,
            center_z_mm=10.0,
            min_ligament_mm=1.6,
            target_open_area_mm2=16.0,
            corner_radius_mm=1.0,
            slots=[
                VentSlot(
                    id="vent-slot-0",
                    center_u_mm=0.0,
                    center_z_mm=10.0,
                    width_mm=8.0,
                    height_mm=2.0,
                )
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
        )
