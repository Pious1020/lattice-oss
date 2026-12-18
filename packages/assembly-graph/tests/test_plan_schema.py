import json

from assembly_graph.graph import AssemblyGraph
from design_state import Frame, Interface, Mate, MateSide, PartSpec, Requirement, Transform


def test_plan_entity_json_round_trip_preserves_graph_shape():
    req = Requirement(id="req-clearance", text="2mm clearance", kind="geometric")
    spec = PartSpec(
        id="spec-plate",
        component="cmp-plate",
        description="mounting plate",
        must_satisfy_interfaces=["ifc-plate-holes"],
    )
    frame = Frame(id="frm-plate", name="plate")
    fixture_frame = Frame(id="frm-fixture", name="fixture")
    xf = Transform(id="xf-plate", translation_mm=(12, 0, 0))
    ifc = Interface(
        id="ifc-plate-holes",
        component="cmp-plate",
        kind="hole_pattern",
        frame="frm-plate",
        stable_key="plate/holes",
    )
    fixture_ifc = Interface(
        id="ifc-fixture-holes",
        component="cmp-fixture",
        kind="hole_pattern",
        frame="frm-fixture",
        stable_key="fixture/holes",
    )
    mate = Mate(
        id="mate-plate-to-fixture",
        kind="hole_pattern_align",
        a=MateSide(component="cmp-fixture", interface="ifc-fixture-holes"),
        b=MateSide(component="cmp-plate", interface="ifc-plate-holes"),
    )

    entities = [req, spec, frame, fixture_frame, xf, ifc, fixture_ifc, mate]
    payload = [entity.model_dump(mode="json") for entity in entities]

    reloaded = [type(entity).model_validate(item) for entity, item in zip(entities, json.loads(json.dumps(payload)))]

    assert reloaded == entities

    graph = AssemblyGraph(reloaded)
    assert graph.interfaces["ifc-plate-holes"].component == "cmp-plate"
    assert graph.mates["mate-plate-to-fixture"].b.interface == "ifc-plate-holes"
