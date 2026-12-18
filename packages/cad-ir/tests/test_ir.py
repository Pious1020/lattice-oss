from cad_ir import Fault, apply_fault, build_part_ir, derive_postconditions, probes_from_postconditions
from design_state import Envelope, Interface, PartSpec


def plate_spec():
    spec = PartSpec(
        id="spec-mount-plate", component="cmp-mount-plate", description="cam plate",
        must_satisfy_interfaces=["ifc-cam", "ifc-rail"],
        parameters={"template": "plate", "size_mm": 50.0, "thickness_mm": 4.0, "fillet_mm": 3.0},
        envelope_bbox_mm=Envelope(min=(-26, -26, -0.1), max=(26, 26, 4.1)),
    )
    ifcs = {
        "ifc-cam": Interface(id="ifc-cam", component="cmp-mount-plate", kind="boss_pattern",
                             frame="frm-p", stable_key="p/cam",
                             spec={"pattern": "rect", "nx": 2, "ny": 2, "dx_mm": 30.0,
                                   "dy_mm": 30.0, "hole_dia_mm": 3.6}),
        "ifc-rail": Interface(id="ifc-rail", component="cmp-mount-plate", kind="hole_pattern",
                              frame="frm-p", stable_key="p/rail",
                              spec={"pattern": "line", "n": 2, "pitch_mm": 20.0, "axis": "y",
                                    "hole_dia_mm": 5.5}),
    }
    return spec, ifcs


def test_ir_built_from_state_realizes_all_interfaces():
    spec, ifcs = plate_spec()
    ir = build_part_ir(spec, ifcs)
    assert ir.missing_realizations() == []
    holes = ir.features_of("hole")
    assert len(holes) == 6  # 4 cam + 2 rail
    cam = sorted(h.position for h in holes if h.provenance.interface == "ifc-cam")
    assert cam == [(-15.0, -15.0), (-15.0, 15.0), (15.0, -15.0), (15.0, 15.0)]
    rail = sorted(h.position for h in holes if h.provenance.interface == "ifc-rail")
    assert rail == [(0.0, -10.0), (0.0, 10.0)]


def test_postconditions_and_probes_derive_from_ir():
    spec, ifcs = plate_spec()
    ir = build_part_ir(spec, ifcs)
    pcs = derive_postconditions(ir)
    kinds = {p["kind"] for p in pcs}
    assert {"bore_clear", "hole_wall", "solid_valid"} <= kinds
    probes = probes_from_postconditions(pcs)
    assert len(probes) == 6
    assert all(p["id"].startswith(("ifc-cam-", "ifc-rail-")) for p in probes)


def test_fault_mutates_geometry_but_not_intent():
    spec, ifcs = plate_spec()
    ir = build_part_ir(spec, ifcs)
    broken = apply_fault(ir, Fault(kind="shift_holes", interface="ifc-cam", dx_mm=3.0))
    moved = [h for h in broken.features_of("hole") if h.provenance.interface == "ifc-cam"]
    assert all(h.position[0] in (-12.0, 18.0) for h in moved)
    # probes still derive from the CLEAN ir — intent unchanged
    clean_probes = probes_from_postconditions(derive_postconditions(ir))
    assert sorted(p["origin"][0] for p in clean_probes if p["id"].startswith("ifc-cam")) == \
        [-15.0, -15.0, 15.0, 15.0]


def test_drop_feature_fault():
    spec, ifcs = plate_spec()
    ir = build_part_ir(spec, ifcs)
    broken = apply_fault(ir, Fault(kind="drop_feature", interface="ifc-rail"))
    assert len(broken.features_of("hole")) == 4
    assert broken.missing_realizations() == ["ifc-rail"]
