"""Acceptance tests for AssemblyGraph facade (T08).

Fixture pattern mirrors packages/assembly-graph/tests/test_graph.py.
All assertions compare facade results against the raw underlying functions
to guarantee the facade is a pure wrapper with no new logic.
"""

from __future__ import annotations

import pytest
from design_state import Component, Frame, Interface, Mate, MateSide
from assembly_graph.graph import AssemblyGraph
from assembly_graph.depgraph import DependencyGraph
from assembly_graph.mates import solve_assembly, interface_pose_in_component
from assembly_graph.transform import IDENTITY


# ---------------------------------------------------------------------------
# Helpers / fixture factory
# ---------------------------------------------------------------------------

def _ifc(id_: str, comp: str, origin: tuple, normal: tuple = (0, 0, 1)) -> Interface:
    return Interface(
        id=id_,
        component=comp,
        kind="hole_pattern",
        frame=f"frm-{comp[4:]}",
        spec={"origin_in_frame": list(origin), "normal": list(normal)},
        stable_key=f"{comp}/{id_}",
    )


def _cmp(id_: str, name: str, frame: str | None = None, interfaces: list[str] | None = None):
    return Component(
        id=id_,
        name=name,
        kind="reference",
        frame=frame,
        interfaces=interfaces or [],
    )


def _build_two_component_assembly():
    """
    plate (root) + cam mated to plate.
    plate interface: top face at z=4, +Z normal.
    cam interface: bottom face at z=0, -Z normal.
    offset_mm=2 → cam sits 2 mm above plate top face (cam origin at z=6).
    """
    ifc_plate = _ifc("ifc-plate-bosses", "cmp-plate", (0, 0, 4.0))
    ifc_cam = _ifc("ifc-cam-holes", "cmp-cam", (0, 0, 0), normal=(0, 0, -1))

    mate = Mate(
        id="mate-cam-to-plate",
        kind="hole_pattern_align",
        a=MateSide(component="cmp-plate", interface="ifc-plate-bosses"),
        b=MateSide(component="cmp-cam", interface="ifc-cam-holes"),
        params={"offset_mm": 2.0},
    )

    cmp_plate = _cmp("cmp-plate", "Plate", interfaces=["ifc-plate-bosses"])
    cmp_cam = _cmp("cmp-cam", "Camera", interfaces=["ifc-cam-holes"])

    frm_plate = Frame(id="frm-plate", name="plate")
    frm_cam = Frame(id="frm-cam", name="cam")

    entities = [cmp_plate, cmp_cam, ifc_plate, ifc_cam, mate, frm_plate, frm_cam]
    return entities, mate, ifc_plate, ifc_cam


def _build_three_component_chain():
    """plate → arm → sensor (linear chain of mates)."""
    ifc_p_top = _ifc("ifc-plate-top", "cmp-plate", (0, 0, 5.0))
    ifc_arm_bot = _ifc("ifc-arm-bot", "cmp-arm", (0, 0, 0), normal=(0, 0, -1))
    ifc_arm_top = _ifc("ifc-arm-top", "cmp-arm", (0, 0, 10.0))
    ifc_sens = _ifc("ifc-sens-bot", "cmp-sens", (0, 0, 0), normal=(0, 0, -1))

    mate1 = Mate(
        id="mate-arm-to-plate",
        kind="hole_pattern_align",
        a=MateSide(component="cmp-plate", interface="ifc-plate-top"),
        b=MateSide(component="cmp-arm", interface="ifc-arm-bot"),
        params={"offset_mm": 0.0},
    )
    mate2 = Mate(
        id="mate-sens-to-arm",
        kind="hole_pattern_align",
        a=MateSide(component="cmp-arm", interface="ifc-arm-top"),
        b=MateSide(component="cmp-sens", interface="ifc-sens-bot"),
        params={"offset_mm": 1.0},
    )

    entities = [
        _cmp("cmp-plate", "Plate", interfaces=["ifc-plate-top"]),
        _cmp("cmp-arm", "Arm", interfaces=["ifc-arm-bot", "ifc-arm-top"]),
        _cmp("cmp-sens", "Sensor", interfaces=["ifc-sens-bot"]),
        ifc_p_top, ifc_arm_bot, ifc_arm_top, ifc_sens,
        mate1, mate2,
        Frame(id="frm-plate", name="plate"),
        Frame(id="frm-arm", name="arm"),
        Frame(id="frm-sens", name="sens"),
    ]
    return entities


# ---------------------------------------------------------------------------
# solve(): results match underlying solve_assembly
# ---------------------------------------------------------------------------

class TestSolve:
    def test_solve_results_match_underlying(self):
        entities, mate, ifc_plate, ifc_cam = _build_two_component_assembly()
        ag = AssemblyGraph(entities)

        facade_poses = ag.solve(root_component="cmp-plate")

        raw_poses = solve_assembly(
            [mate],
            {ifc_plate.id: ifc_plate, ifc_cam.id: ifc_cam},
            root_component="cmp-plate",
        )

        assert set(facade_poses.keys()) == set(raw_poses.keys())
        for cid, raw_pose in raw_poses.items():
            assert facade_poses[cid].almost_equal(raw_pose), (
                f"Pose mismatch for {cid}: {facade_poses[cid]} vs {raw_pose}"
            )

    def test_autodetect_root(self):
        """Auto-detected root must match the component that never appears as mate b."""
        entities, mate, ifc_plate, ifc_cam = _build_two_component_assembly()
        ag = AssemblyGraph(entities)

        poses_auto = ag.solve()           # root auto-detected (should be cmp-plate)
        poses_explicit = ag.solve(root_component="cmp-plate")

        assert set(poses_auto.keys()) == set(poses_explicit.keys())
        for cid in poses_explicit:
            assert poses_auto[cid].almost_equal(poses_explicit[cid])

    def test_solve_caches_result(self):
        entities, _, _, _ = _build_two_component_assembly()
        ag = AssemblyGraph(entities)
        poses1 = ag.solve(root_component="cmp-plate")
        poses2 = ag.solve(root_component="cmp-plate")
        # same object returned (dict identity) — cache hit
        assert poses1 is poses2

    def test_three_component_chain(self):
        entities = _build_three_component_chain()
        ag = AssemblyGraph(entities)
        poses = ag.solve(root_component="cmp-plate")
        assert "cmp-plate" in poses
        assert "cmp-arm" in poses
        assert "cmp-sens" in poses


# ---------------------------------------------------------------------------
# world_transform() / unsolved access raises
# ---------------------------------------------------------------------------

class TestWorldTransform:
    def test_raises_before_solve(self):
        entities, _, _, _ = _build_two_component_assembly()
        ag = AssemblyGraph(entities)
        with pytest.raises(RuntimeError, match="not been solved"):
            ag.world_transform("cmp-plate")

    def test_root_is_identity(self):
        entities, _, _, _ = _build_two_component_assembly()
        ag = AssemblyGraph(entities)
        ag.solve(root_component="cmp-plate")
        root_pose = ag.world_transform("cmp-plate")
        assert root_pose.almost_equal(IDENTITY)

    def test_known_placement(self):
        """Camera origin must be at z=6 (plate top at z=4, offset=2)."""
        entities, _, _, _ = _build_two_component_assembly()
        ag = AssemblyGraph(entities)
        ag.solve(root_component="cmp-plate")
        cam_pose = ag.world_transform("cmp-cam")
        assert cam_pose.apply((0, 0, 0)) == pytest.approx((0, 0, 6.0))

    def test_unknown_component_raises(self):
        entities, _, _, _ = _build_two_component_assembly()
        ag = AssemblyGraph(entities)
        ag.solve(root_component="cmp-plate")
        with pytest.raises(KeyError):
            ag.world_transform("cmp-nonexistent")


# ---------------------------------------------------------------------------
# relative_transform(): identity compose check
# ---------------------------------------------------------------------------

class TestRelativeTransform:
    def test_relative_to_self_is_identity(self):
        entities, _, _, _ = _build_two_component_assembly()
        ag = AssemblyGraph(entities)
        ag.solve(root_component="cmp-plate")
        rel = ag.relative_transform("cmp-plate", "cmp-plate")
        assert rel.almost_equal(IDENTITY)

    def test_relative_inverse_compose(self):
        """rel(a, b) composed with rel(b, a) should be identity."""
        entities, _, _, _ = _build_two_component_assembly()
        ag = AssemblyGraph(entities)
        ag.solve(root_component="cmp-plate")

        ab = ag.relative_transform("cmp-plate", "cmp-cam")
        ba = ag.relative_transform("cmp-cam", "cmp-plate")
        composed = ab.compose(ba)
        assert composed.almost_equal(IDENTITY), f"Expected identity, got {composed}"

    def test_relative_matches_manual_computation(self):
        entities, _, _, _ = _build_two_component_assembly()
        ag = AssemblyGraph(entities)
        ag.solve(root_component="cmp-plate")

        world_plate = ag.world_transform("cmp-plate")
        world_cam = ag.world_transform("cmp-cam")
        expected = world_plate.inverse().compose(world_cam)
        got = ag.relative_transform("cmp-plate", "cmp-cam")
        assert got.almost_equal(expected)


# ---------------------------------------------------------------------------
# dependents_of() / mark_dirty() / rebuild_order()
# ---------------------------------------------------------------------------

class TestDependencyMethods:
    def _dep_entities(self):
        from design_state import PartSpec, Requirement
        req = Requirement(id="req-stnd", text="30mm standoff", kind="geometric")
        frm = Frame(id="frm-plate", name="plate")
        ifc = Interface(
            id="ifc-holes", component="cmp-plate", kind="hole_pattern",
            frame="frm-plate", stable_key="plate/holes",
        )
        spec = PartSpec(
            id="spec-plate", component="cmp-plate", description="plate",
            must_satisfy_interfaces=["ifc-holes"],
        )
        cmp = _cmp("cmp-plate", "Plate", frame="frm-plate", interfaces=["ifc-holes"])
        return [req, frm, ifc, spec, cmp]

    def test_dependents_of_matches_dep_graph(self):
        ents = self._dep_entities()
        ag = AssemblyGraph(ents)
        dep_graph = DependencyGraph(ents)

        facade_deps = ag.dependents_of("frm-plate")
        raw_deps = [d.entity for d in dep_graph.dirty_from("frm-plate")]

        assert facade_deps == raw_deps

    def test_mark_dirty_returns_dirty_nodes_and_clears_cache(self):
        ents = self._dep_entities()
        ag = AssemblyGraph(ents)

        # Pre-solve so cache is populated
        # (no mates here, so solve just puts cmp-plate at identity)
        ag._poses = {"cmp-plate": IDENTITY}  # inject cache manually

        dirty = ag.mark_dirty("frm-plate")
        assert isinstance(dirty, list)
        assert all(hasattr(d, "entity") for d in dirty)
        # Cache must have been cleared
        assert ag._poses is None

    def test_rebuild_order_matches_dep_graph(self):
        ents = self._dep_entities()
        ag = AssemblyGraph(ents)
        dep_graph = DependencyGraph(ents)

        ids = {"frm-plate", "ifc-holes", "spec-plate"}
        facade_order = ag.rebuild_order(ids)
        raw_order = dep_graph.topo_order(ids)

        # Orders must be topologically equivalent (same elements, upstream before downstream)
        assert set(facade_order) == set(raw_order)
        assert facade_order == raw_order


# ---------------------------------------------------------------------------
# interface_world_pose()
# ---------------------------------------------------------------------------

class TestInterfaceWorldPose:
    def test_interface_world_pose_matches_manual_composition(self):
        entities, _, ifc_plate, ifc_cam = _build_two_component_assembly()
        ag = AssemblyGraph(entities)
        ag.solve(root_component="cmp-plate")

        for ifc in (ifc_plate, ifc_cam):
            facade_pose = ag.interface_world_pose(ifc.id)

            comp_world = ag.world_transform(ifc.component)
            expected = comp_world.compose(interface_pose_in_component(ifc))

            assert facade_pose.almost_equal(expected), (
                f"Interface {ifc.id}: got {facade_pose}, expected {expected}"
            )

    def test_interface_world_pose_raises_without_solve(self):
        entities, _, ifc_plate, _ = _build_two_component_assembly()
        ag = AssemblyGraph(entities)
        with pytest.raises(RuntimeError, match="not been solved"):
            ag.interface_world_pose(ifc_plate.id)
