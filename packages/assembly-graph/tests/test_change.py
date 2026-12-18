
from design_state.models import PartSpec, Interface, Component, FastenerSpec, Mate, MateSide
from assembly_graph.change import classify_change, classify_change_sets

def test_change_standoff_param():
    old_spec = PartSpec(
        id="spec-standoff-1",
        component="cmp-c1",
        description="Standoff",
        must_satisfy_interfaces=[],
        parameters={"length": 10.0}
    )
    new_spec = PartSpec(
        id="spec-standoff-1",
        component="cmp-c1",
        description="Standoff",
        must_satisfy_interfaces=[],
        parameters={"length": 12.0}
    )
    assert classify_change(old_spec, new_spec) == "param_only"


def test_change_hole_dia():
    old_iface = Interface(
        id="ifc-1",
        component="cmp-c1",
        kind="hole_pattern",
        frame="frm-f1",
        stable_key="c1/hole",
        spec={"hole_dia_mm": 3.0}
    )
    new_iface = Interface(
        id="ifc-1",
        component="cmp-c1",
        kind="hole_pattern",
        frame="frm-f1",
        stable_key="c1/hole",
        spec={"hole_dia_mm": 4.0}
    )
    assert classify_change(old_iface, new_iface) == "interface_affecting"


def test_change_connector_cutout_is_interface_affecting():
    common = {
        "id": "ifc-usb-c",
        "component": "cmp-enclosure",
        "kind": "connector_keepout",
        "frame": "frm-enclosure",
        "stable_key": "spec-enclosure/usb-c-port",
    }
    old_iface = Interface(
        **common,
        spec={
            "cutout": {"width_mm": 10.6, "height_mm": 4.8},
            "required_opening": {"width_mm": 10.6, "height_mm": 4.8},
        },
    )
    new_iface = old_iface.model_copy(
        update={
            "spec": {
                **old_iface.spec,
                "cutout": {"width_mm": 11.6, "height_mm": 4.8},
            }
        }
    )

    assert classify_change(old_iface, new_iface) == "interface_affecting"


def test_change_thread():
    old_comp = Component(
        id="cmp-c1",
        name="Screw",
        kind="fastener",
        fastener=FastenerSpec(standard="ISO 7380", thread="M3", length_mm=10.0, head="cap")
    )
    new_comp = Component(
        id="cmp-c1",
        name="Screw",
        kind="fastener",
        fastener=FastenerSpec(standard="ISO 7380", thread="M4", length_mm=10.0, head="cap")
    )
    assert classify_change(old_comp, new_comp) == "interface_affecting"


def test_remove_mate():
    mate1 = Mate(
        id="mate-m1",
        kind="plane_on_plane",
        a=MateSide(component="cmp-c1", interface="ifc-i1"),
        b=MateSide(component="cmp-c2", interface="ifc-i2")
    )
    
    old_list = [mate1]
    new_list = []
    
    assert classify_change_sets(old_list, new_list) == "topology"


def test_change_mate_kind():
    mate1 = Mate(
        id="mate-m1",
        kind="plane_on_plane",
        a=MateSide(component="cmp-c1", interface="ifc-i1"),
        b=MateSide(component="cmp-c2", interface="ifc-i2")
    )
    mate2 = Mate(
        id="mate-m1",
        kind="axis_coincident",
        a=MateSide(component="cmp-c1", interface="ifc-i1"),
        b=MateSide(component="cmp-c2", interface="ifc-i2")
    )
    assert classify_change(mate1, mate2) == "topology"
