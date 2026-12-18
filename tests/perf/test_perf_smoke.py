import time

from assembly_graph.transform import Pose
from assembly_graph.depgraph import DependencyGraph
from assembly_graph.mates import solve_assembly
from design_state.store import StateStore
from design_state.models import (
    Requirement,
    Interface,
    Frame,
    PartSpec,
    Mate,
    MateSide,
)

def test_pose_composition_perf():
    """1k Pose compositions < 0.5s"""
    p1 = Pose(t=(1.0, 2.0, 3.0), q=(1.0, 0.0, 0.0, 0.0))
    p2 = Pose(t=(0.5, -1.0, 2.0), q=(0.70710678, 0.70710678, 0, 0))

    start = time.monotonic()
    for _ in range(1000):
        p1 = p1.compose(p2)
    end = time.monotonic()
    elapsed = end - start

    print(f"\n[PERF] 1k Pose compositions took: {elapsed:.6f}s")
    assert elapsed < 0.5, f"1k Pose compositions took too long: {elapsed:.6f}s"

def test_depgraph_build_dirty_propagation_perf():
    """DependencyGraph build + dirty_from on 500 synthetic entities < 1.0s"""
    # Build 500 entities (168 frames, 166 interfaces, 166 specs)
    entities = []
    
    # 168 frames
    for i in range(168):
        parent = f"frm-{i-1}" if i > 0 else None
        entities.append(
            Frame(
                id=f"frm-{i}",
                name=f"Frame {i}",
                parent=parent,
            )
        )
        
    # 166 interfaces (each depends on a frame)
    for i in range(166):
        entities.append(
            Interface(
                id=f"ifc-{i}",
                component=f"cmp-{i}",
                kind="hole_pattern",
                frame=f"frm-{i}",
                spec={"origin_in_frame": [0.0, 0.0, 0.0], "normal": [0.0, 0.0, 1.0]},
                stable_key=f"cmp-{i}/ifc-{i}",
            )
        )
        
    # 166 part specs (each depends on an interface)
    for i in range(166):
        entities.append(
            PartSpec(
                id=f"spec-{i}",
                component=f"cmp-{i}",
                description=f"Part Spec {i}",
                must_satisfy_interfaces=[f"ifc-{i}"],
            )
        )

    # Time DependencyGraph construction and dirty_from
    start = time.monotonic()
    graph = DependencyGraph(entities)
    dirty_nodes = graph.dirty_from("frm-0")
    end = time.monotonic()
    elapsed = end - start

    print(f"\n[PERF] DependencyGraph build + dirty_from on 500 entities took: {elapsed:.6f}s")
    # Verify that it dirtied downstream nodes
    assert len(dirty_nodes) > 0, "No dirty nodes generated"
    assert elapsed < 1.0, f"DependencyGraph build + dirty_from took too long: {elapsed:.6f}s"

def test_state_store_save_load_perf(tmp_path):
    """StateStore durable save+load stays within a linear per-entity budget.

    ``save_many`` fsyncs every entity before its atomic replace.  Fsync latency
    is supplied by the host filesystem and differs by orders of magnitude
    between a local SSD and GitHub's shared runner, so a fixed 3-second machine
    benchmark was not portable.  A 25 ms/entity ceiling still catches quadratic
    or accidentally serialized extra-I/O regressions while preserving the
    durability contract under CI variance.
    """
    store = StateStore(tmp_path)
    
    # Generate 300 requirements
    entities = [
        Requirement(
            id=f"req-{i}",
            text=f"Requirement {i}",
            kind="geometric",
            source="user",
            status="active",
        )
        for i in range(300)
    ]

    start = time.monotonic()
    # Save entities
    store.save_many(entities)
    # Load all entities
    loaded_entities = store.all_entities()
    end = time.monotonic()
    elapsed = end - start

    print(f"\n[PERF] StateStore save+load of 300 entities took: {elapsed:.6f}s")
    assert len(loaded_entities) == 300, f"Expected 300 loaded entities, got {len(loaded_entities)}"
    budget = max(3.0, len(entities) * 0.025)
    assert elapsed < budget, (
        f"StateStore save+load took too long: {elapsed:.6f}s "
        f"(budget {budget:.3f}s for {len(entities)} durably synced entities)"
    )

def test_solve_assembly_perf():
    """solve_assembly with a 20-mate chain < 0.5s"""
    # 21 components (cmp-0 to cmp-20)
    # 20 mates connecting them in a chain: cmp-0 <-> cmp-1 <-> ... <-> cmp-20
    interfaces = {}
    for i in range(21):
        if i > 0:
            interfaces[f"ifc-{i}-a"] = Interface(
                id=f"ifc-{i}-a",
                component=f"cmp-{i}",
                kind="hole_pattern",
                frame=f"frm-{i}",
                spec={"origin_in_frame": [0.0, 0.0, 0.0], "normal": [0.0, 0.0, 1.0]},
                stable_key=f"cmp-{i}/ifc-{i}-a",
            )
        if i < 20:
            interfaces[f"ifc-{i}-b"] = Interface(
                id=f"ifc-{i}-b",
                component=f"cmp-{i}",
                kind="hole_pattern",
                frame=f"frm-{i}",
                spec={"origin_in_frame": [0.0, 0.0, 0.0], "normal": [0.0, 0.0, 1.0]},
                stable_key=f"cmp-{i}/ifc-{i}-b",
            )

    mates = []
    for i in range(1, 21):
        mates.append(
            Mate(
                id=f"mate-{i}",
                kind="hole_pattern_align",
                a=MateSide(component=f"cmp-{i-1}", interface=f"ifc-{i-1}-b"),
                b=MateSide(component=f"cmp-{i}", interface=f"ifc-{i}-a"),
            )
        )

    start = time.monotonic()
    poses = solve_assembly(mates, interfaces, root_component="cmp-0")
    end = time.monotonic()
    elapsed = end - start

    print(f"\n[PERF] solve_assembly with 20-mate chain took: {elapsed:.6f}s")
    assert len(poses) == 21, f"Expected 21 solved component poses, got {len(poses)}"
    assert elapsed < 0.5, f"solve_assembly took too long: {elapsed:.6f}s"
