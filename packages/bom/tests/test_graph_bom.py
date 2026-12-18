from bom.builder import build_bom, to_csv, to_markdown
from bom.graph_bom import build_bom_from_state, validate_bom
from design_state.models import Component, FastenerSpec, GeometryRef, InputArtifact


def test_build_bom_from_state():
    c1 = Component(
        id="cmp-1",
        name="screw1",
        kind="fastener",
        fastener=FastenerSpec(standard="ISO 7380", thread="M2.5", length_mm=10, head="button", qty=2),
    )
    c2 = Component(
        id="cmp-2",
        name="screw2",
        kind="fastener",
        fastener=FastenerSpec(standard="ISO 7380", thread="M2.5", length_mm=10, head="button", qty=4),
    )
    c3 = Component(id="cmp-3", name="plate", kind="generated")

    bom = build_bom_from_state([c1, c2, c3])

    assert len(bom) == 2

    plate_item = next(i for i in bom if i.component == "cmp-3")
    assert plate_item.qty == 1.0
    assert plate_item.source_kind == "print"

    fastener_item = next(i for i in bom if i.component != "cmp-3")
    assert fastener_item.qty == 6.0
    assert set(fastener_item.component.split(",")) == {"cmp-1", "cmp-2"}
    assert fastener_item.source_kind == "buy"

    assert validate_bom([c1, c2, c3], bom) == []

    # Check validation errors
    # missing line
    bad_bom1 = [plate_item]
    errs1 = validate_bom([c1, c2, c3], bad_bom1)
    assert any("fastener component with no line" in e for e in errs1)

    # qty mismatch unmerged
    bom2 = build_bom_from_state([c1, c3])
    bom2[0].qty = 99.0
    bom2[1].qty = 99.0
    errs2 = validate_bom([c1, c3], bom2)
    assert any("line qty mismatch vs FastenerSpec.qty" in e for e in errs2)

    # qty mismatch merged
    bom3 = build_bom_from_state([c1, c2, c3])
    fastener_item3 = next(i for i in bom3 if "cmp-1" in i.component)
    fastener_item3.qty = 99.0
    errs3 = validate_bom([c1, c2, c3], bom3)
    assert any("merged-line qty != sum" in e for e in errs3)


def test_bom_categories_and_reference_provenance_are_canonical():
    input_sha = "a" * 64
    input_artifact = InputArtifact(
        id="inp-approved-pcb",
        kind="reference_step",
        path="inputs/approved-pcb.step",
        sha256=input_sha,
        provenance={
            "source": "customer",
            "revision": "PCB-A",
            "approval_ticket": "REF-001",
        },
    )
    reference = Component(
        id="cmp-reference-pcb",
        name="Approved customer PCB",
        kind="reference",
        source={"customer_part_number": "PCB-A"},
        frame="frm-reference-pcb",
        geometry=GeometryRef(
            kind="step_ref",
            input_artifact=input_artifact.id,
            sha256=input_sha,
            source_datum={"id": "dat-step-origin", "kind": "step_origin"},
            target_frame="frm-reference-pcb",
            target_interface="ifc-reference-pcb-datum",
            translation_mm=(0.0, 0.0, 0.0),
            rotation_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
            units="mm",
            coordinate_convention="right-handed-z-up",
            approval="user_approved",
        ),
    )
    generated = Component(id="cmp-generated", name="Printed shell", kind="generated")
    standard = Component(id="cmp-standard", name="Purchased insert", kind="standard")
    fastener = Component(
        id="cmp-fastener",
        name="M3 screw",
        kind="fastener",
        fastener=FastenerSpec(
            standard="ISO 4762",
            thread="M3",
            length_mm=8.0,
            head="cap",
        ),
    )

    items = build_bom_from_state(
        [input_artifact, reference, generated, standard, fastener]
    )
    by_component = {item.component: item for item in items}

    reference_item = by_component[reference.id]
    assert reference_item.source_kind == "provided_by_user"
    assert by_component[generated.id].source_kind == "print"
    assert by_component[standard.id].source_kind == "buy"
    assert by_component[fastener.id].source_kind == "buy"
    assert input_sha in reference_item.notes
    assert "inp-approved-pcb" in reference_item.notes
    assert '"source": "customer"' in reference_item.notes
    assert '"approval_ticket": "REF-001"' in reference_item.notes
    assert '"customer_part_number": "PCB-A"' in reference_item.notes

    component_only_item = build_bom([reference])[0]
    assert component_only_item.source_kind == "provided_by_user"
    assert input_sha in component_only_item.notes
    assert input_sha in to_csv([reference_item])
    assert input_sha in to_markdown([reference_item])
