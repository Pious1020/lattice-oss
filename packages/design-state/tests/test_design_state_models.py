import math

import pytest
from design_state import (
    Attempt,
    Component,
    ComponentHeightEvidence,
    FastenerSpec,
    Interface,
    Mate,
    MateSide,
    Transform,
    parse_entity,
)
from design_state.store import StateStore


def test_id_prefix_enforced():
    with pytest.raises(ValueError):
        Interface(
            id="cmp-wrong-prefix", component="cmp-x", kind="hole_pattern",
            frame="frm-x", stable_key="x/holes",
        )


def test_quaternion_must_be_unit():
    with pytest.raises(ValueError):
        Transform(id="xf-bad-rot", rotation_quat=(1.0, 1.0, 0.0, 0.0))
    s = 1 / math.sqrt(2)
    t = Transform(id="xf-ok-rot", rotation_quat=(s, 0.0, s, 0.0))
    assert t.rotation_quat[0] == pytest.approx(s)


def test_fastener_kind_requires_spec():
    with pytest.raises(ValueError):
        Component(id="cmp-screw-a", name="screw", kind="fastener")
    c = Component(
        id="cmp-screw-a", name="screw", kind="fastener",
        fastener=FastenerSpec(standard="ISO 7380", thread="M2.5", length_mm=8),
    )
    assert c.fastener.thread == "M2.5"


def test_component_height_evidence_requires_consistent_value_and_provenance():
    supplied = ComponentHeightEvidence(
        height_mm=6.2,
        provenance="derived",
        source={"kind": "datasheet", "artifact": "art-pcb-datasheet"},
        datum="pcb_top",
    )
    assert supplied.height_mm == 6.2

    missing = ComponentHeightEvidence(
        provenance="missing",
        source={"kind": "missing"},
        datum="pcb_top",
    )
    assert missing.height_mm is None

    with pytest.raises(ValueError, match="greater than 0"):
        ComponentHeightEvidence(height_mm=0, provenance="user", datum="pcb_top")
    with pytest.raises(ValueError, match="provenance='missing'"):
        ComponentHeightEvidence(provenance="user", datum="pcb_top")
    with pytest.raises(ValueError, match="cannot use provenance='missing'"):
        ComponentHeightEvidence(height_mm=4, provenance="missing", datum="pcb_top")
    with pytest.raises(ValueError, match="datum"):
        ComponentHeightEvidence(provenance="missing", datum="  ")


def test_component_height_evidence_round_trips_on_component():
    component = Component(
        id="cmp-pcb-height",
        name="PCB",
        kind="reference",
        height_evidence=ComponentHeightEvidence(
            height_mm=4.5,
            provenance="user",
            source={"kind": "brief_parameter"},
            datum="pcb_top",
        ),
    )
    again = parse_entity(component.model_dump())
    assert again == component


def test_clearance_envelope_is_a_canonical_interface_kind():
    interface = Interface(
        id="ifc-pcb-height-envelope",
        component="cmp-pcb",
        kind="clearance_envelope",
        frame="frm-pcb",
        stable_key="generic-pcb/height-envelope",
    )
    assert interface.kind == "clearance_envelope"


def test_round_trip_and_depends_on():
    m = Mate(
        id="mate-cam-to-plate", kind="hole_pattern_align",
        a=MateSide(component="cmp-cam", interface="ifc-cam-holes"),
        b=MateSide(component="cmp-plate", interface="ifc-plate-bosses"),
    )
    again = parse_entity(m.model_dump())
    assert again == m
    assert set(m.depends_on()) == {"cmp-cam", "ifc-cam-holes", "cmp-plate", "ifc-plate-bosses"}


def test_attempt_depends_on_exact_intent_and_execution_artifacts():
    attempt = Attempt(
        id="att-run-part-1",
        run="run-one",
        part_spec="spec-part",
        index=1,
        ir_artifact="art-run-000-part-ir",
        postconditions_artifact="art-run-001-postconditions",
        script_artifact="art-run-002-script",
        facts_artifact="art-run-003-facts",
        geometry_artifacts=["art-run-004-step"],
    )

    assert attempt.depends_on() == [
        "spec-part",
        "art-run-000-part-ir",
        "art-run-001-postconditions",
        "art-run-002-script",
        "art-run-003-facts",
        "art-run-004-step",
    ]


def test_store_save_load_commit(tmp_path):
    store = StateStore(tmp_path)
    t = Transform(id="xf-place-a", translation_mm=(1.0, 2.0, 3.0))
    store.save(t)
    assert store.load("xf-place-a") == t
    v1 = store.commit("initial", ["xf-place-a"])
    assert v1.id == "ver-0000" and v1.parent is None
    t2 = t.model_copy(update={"translation_mm": (9.0, 2.0, 3.0)})
    store.save(t2)
    v2 = store.commit("move", ["xf-place-a"])
    assert v2.parent == "ver-0000"
    assert v2.state_hash != v1.state_hash
    assert store.head().id == v2.id
