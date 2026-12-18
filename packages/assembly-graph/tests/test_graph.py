import pytest
from assembly_graph import DependencyGraph, FrameTree, solve_assembly
from design_state import Frame, Interface, Mate, MateSide, PartSpec, Requirement, Transform


def make_frames():
    return [
        Frame(id="frm-world", name="world"),
        Transform(id="xf-a", translation_mm=(10, 0, 0)),
        Frame(id="frm-a", name="a", parent="frm-world", transform_to_parent="xf-a"),
        Transform(id="xf-b", translation_mm=(0, 5, 0)),
        Frame(id="frm-b", name="b", parent="frm-a", transform_to_parent="xf-b"),
    ]


def test_frame_tree_resolves_chain():
    tree = FrameTree(make_frames())
    assert tree.point_in_world("frm-b", (0, 0, 1)) == pytest.approx((10, 5, 1))


def test_frame_cycle_detected():
    ents = [
        Frame(id="frm-a", name="a", parent="frm-b"),
        Frame(id="frm-b", name="b", parent="frm-a"),
    ]
    with pytest.raises(ValueError, match="cycle"):
        FrameTree(ents).pose_in_world("frm-a")


def test_dirty_propagation_with_causal_path():
    req = Requirement(id="req-standoff", text="30mm standoff", kind="geometric")
    spec = PartSpec(
        id="spec-plate", component="cmp-plate", description="plate",
        must_satisfy_interfaces=["ifc-holes"],
    )
    ifc = Interface(
        id="ifc-holes", component="cmp-plate", kind="hole_pattern",
        frame="frm-plate", stable_key="plate/holes",
    )
    frm = Frame(id="frm-plate", name="plate")
    # spec depends on ifc; ifc depends on frame — patch req into the chain via spec
    spec2 = spec.model_copy(update={"must_satisfy_interfaces": ["ifc-holes"]})
    graph = DependencyGraph([req, spec2, ifc, frm])
    dirty = graph.dirty_from("frm-plate")
    dirty_ids = [d.entity for d in dirty]
    assert dirty_ids == ["ifc-holes", "spec-plate"]  # BFS downstream order
    assert dirty[1].reason["path"] == ["frm-plate", "ifc-holes", "spec-plate"]
    assert graph.has_dirty_upstream("spec-plate", {"ifc-holes"})
    assert not graph.has_dirty_upstream("frm-plate", {"ifc-holes"})


def _ifc(id_, comp, origin, normal=(0, 0, 1)):
    return Interface(
        id=id_, component=comp, kind="hole_pattern", frame=f"frm-{comp[4:]}",
        spec={"origin_in_frame": list(origin), "normal": list(normal)},
        stable_key=f"{comp}/{id_}",
    )


def test_solve_mate_hole_pattern_align():
    # plate top face at z=4, camera holes on its underside plane (normal +Z)
    ifc_plate = _ifc("ifc-plate-bosses", "cmp-plate", (0, 0, 4.0))
    ifc_cam = _ifc("ifc-cam-holes", "cmp-cam", (0, 0, 0), normal=(0, 0, -1))
    mate = Mate(
        id="mate-cam-to-plate", kind="hole_pattern_align",
        a=MateSide(component="cmp-plate", interface="ifc-plate-bosses"),
        b=MateSide(component="cmp-cam", interface="ifc-cam-holes"),
        params={"offset_mm": 2.0},
    )
    poses = solve_assembly(
        [mate], {i.id: i for i in (ifc_plate, ifc_cam)}, root_component="cmp-plate",
    )
    cam = poses["cmp-cam"]
    # camera interface (origin, -Z normal) must sit at plate boss origin + 2mm up,
    # facing back down toward the plate
    assert cam.apply((0, 0, 0)) == pytest.approx((0, 0, 6.0))
    assert cam.rotate((0, 0, -1)) == pytest.approx((0, 0, -1))


def test_over_constrained_rejected():
    ifc_a = _ifc("ifc-a-x", "cmp-a", (0, 0, 0))
    ifc_b = _ifc("ifc-b-x", "cmp-b", (0, 0, 0))
    mates = [
        Mate(id="mate-one", kind="hole_pattern_align",
             a=MateSide(component="cmp-a", interface="ifc-a-x"),
             b=MateSide(component="cmp-b", interface="ifc-b-x")),
        Mate(id="mate-two", kind="plane_on_plane",
             a=MateSide(component="cmp-a", interface="ifc-a-x"),
             b=MateSide(component="cmp-b", interface="ifc-b-x")),
    ]
    with pytest.raises(ValueError, match="over-constrained"):
        solve_assembly(mates, {i.id: i for i in (ifc_a, ifc_b)}, root_component="cmp-a")


def test_disconnected_component_rejected():
    ifc_a = _ifc("ifc-a-x", "cmp-a", (0, 0, 0))
    ifc_c = _ifc("ifc-c-x", "cmp-c", (0, 0, 0))
    mates = [
        Mate(id="mate-float", kind="hole_pattern_align",
             a=MateSide(component="cmp-x", interface="ifc-c-x"),
             b=MateSide(component="cmp-c", interface="ifc-c-x")),
    ]
    with pytest.raises(ValueError, match="unplaceable"):
        solve_assembly(mates, {i.id: i for i in (ifc_a, ifc_c)}, root_component="cmp-a")
