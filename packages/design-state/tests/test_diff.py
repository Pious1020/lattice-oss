from design_state.models import Component, FastenerSpec, Requirement, GeometryRef
from design_state.diff import diff_states, diff_summary

def test_diff_no_change():
    req1 = Requirement(id="req-1", text="Must be light", kind="material")
    cmp1 = Component(id="cmp-1", name="plate", kind="reference", geometry=GeometryRef(kind="none"))

    state_a = [req1, cmp1]
    state_b = [req1, cmp1]

    res = diff_states(state_a, state_b)
    assert res == {
        "added": [],
        "removed": [],
        "changed": []
    }
    assert diff_summary(res) == "No changes"


def test_diff_added_and_removed():
    req1 = Requirement(id="req-1", text="Must be light", kind="material")
    cmp1 = Component(id="cmp-1", name="plate", kind="reference", geometry=GeometryRef(kind="none"))
    cmp2 = Component(id="cmp-2", name="bracket", kind="reference", geometry=GeometryRef(kind="none"))
    cmp3 = Component(id="cmp-3", name="spacer", kind="reference", geometry=GeometryRef(kind="none"))

    # cmp1 is removed, cmp2 and cmp3 are added (out of order to test sorting)
    state_a = [req1, cmp1]
    state_b = [req1, cmp3, cmp2]

    res = diff_states(state_a, state_b)
    assert res["added"] == ["cmp-2", "cmp-3"]
    assert res["removed"] == ["cmp-1"]
    assert res["changed"] == []

    summary = diff_summary(res)
    assert "Added 2 (cmp-2, cmp-3)" in summary
    assert "Removed 1 (cmp-1)" in summary


def test_diff_param_change():
    req_a = Requirement(
        id="req-1",
        text="Must be light",
        kind="material",
        params={"max_mass_g": 100.0}
    )
    req_b = Requirement(
        id="req-1",
        text="Must be light",
        kind="material",
        params={"max_mass_g": 120.0, "safety_factor": 1.5}
    )

    res = diff_states([req_a], [req_b])
    assert res["added"] == []
    assert res["removed"] == []
    assert len(res["changed"]) == 1

    change = res["changed"][0]
    assert change["id"] == "req-1"
    
    # Path sorting check: "params.max_mass_g" vs "params.safety_factor"
    assert change["fields"] == [
        {"path": "params.max_mass_g", "old": 100.0, "new": 120.0},
        {"path": "params.safety_factor", "old": None, "new": 1.5}
    ]

    assert diff_summary(res) == "Changed 1 (req-1)"


def test_diff_nested_fastener_change():
    cmp_a = Component(
        id="cmp-screw",
        name="screw",
        kind="fastener",
        fastener=FastenerSpec(standard="ISO 7380", thread="M2.5", length_mm=8.0)
    )
    cmp_b = Component(
        id="cmp-screw",
        name="screw",
        kind="fastener",
        fastener=FastenerSpec(standard="ISO 7380", thread="M2.5", length_mm=10.0, qty=2)
    )

    res = diff_states([cmp_a], [cmp_b])
    assert len(res["changed"]) == 1
    change = res["changed"][0]
    assert change["id"] == "cmp-screw"
    assert change["fields"] == [
        {"path": "fastener.length_mm", "old": 8.0, "new": 10.0},
        {"path": "fastener.qty", "old": 1, "new": 2}
    ]


def test_diff_list_elements():
    cmp_a = Component(
        id="cmp-1",
        name="plate",
        kind="reference",
        interfaces=["ifc-1", "ifc-2"]
    )
    cmp_b = Component(
        id="cmp-1",
        name="plate",
        kind="reference",
        interfaces=["ifc-1", "ifc-3", "ifc-4"]
    )

    res = diff_states([cmp_a], [cmp_b])
    assert len(res["changed"]) == 1
    change = res["changed"][0]
    assert change["id"] == "cmp-1"
    assert change["fields"] == [
        {"path": "interfaces[1]", "old": "ifc-2", "new": "ifc-3"},
        {"path": "interfaces[2]", "old": None, "new": "ifc-4"}
    ]


def test_diff_type_change():
    # To test type change safely under prefix enforcement, we temporarily register
    # two dummy types sharing the same prefix "dum".
    from design_state.ids import PREFIXES
    PREFIXES["dummy_a"] = "dum"
    PREFIXES["dummy_b"] = "dum"

    class DummyA(Component):
        type: str = "dummy_a"

    class DummyB(Component):
        type: str = "dummy_b"

    # Both instances have the same ID starting with "dum-"
    a = DummyA(id="dum-1", name="plate", kind="reference", geometry=GeometryRef(kind="none"))
    b = DummyB(id="dum-1", name="plate", kind="reference", geometry=GeometryRef(kind="none"))

    res = diff_states([a], [b])
    assert len(res["changed"]) == 1
    change = res["changed"][0]
    assert change["id"] == "dum-1"
    
    # Verify that the "type" field shows the change
    type_change = [f for f in change["fields"] if f["path"] == "type"]
    assert len(type_change) == 1
    assert type_change[0] == {"path": "type", "old": "dummy_a", "new": "dummy_b"}



def test_diff_summary_truncation():
    # If more than 3 entities are in a category, it should truncate names
    diff_large = {
        "added": ["id1", "id2", "id3", "id4"],
        "removed": ["id5", "id6"],
        "changed": [{"id": "id7"}, {"id": "id8"}, {"id": "id9"}, {"id": "id10"}]
    }
    summary = diff_summary(diff_large)
    assert summary == "Added 4, Removed 2 (id5, id6), Changed 4"
