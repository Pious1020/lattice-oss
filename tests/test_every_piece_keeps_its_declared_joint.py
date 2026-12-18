"""142 of 193 parts had no declared joint, so 193 poses were guesses.

The full chain, measured on the v8 run 20260807-025423 and closed arithmetically:

    the planner emitted 27 interface nodes, expanding to 1063 piece pairs
    the old count cap kept 128 of them
    those 128 pairs name 51 DISTINCT PARTS of 193
    parts_without_declared_interface: 139   (my own recount: 142)
    poses_derived_from_mates: []            nothing to derive from
    placement_basis: "stated"               every pose a model guess
    101 declared joints then measured a median 220 mm apart

A pose is derived only where a joint is DECLARED and both sides carry a measured feature of
agreeing diameter. That run HAD the features -- 98 of them across 21 parts -- and derived
nothing, because the joints naming those parts had been dropped. The features were never the
bottleneck; the declaration was.

The cap is fixed: the joint list is bounded by prompt characters now, which admits all 1063.
Nothing, however, guards the PROPERTY the cap violated. A future bound, a future dedup, a
future filter anywhere between the plan and the placer can silently take a piece's only joint
away again, and the symptom -- a scatter of individually correct parts -- looks nothing like
its cause.

So this pins the property rather than the constant: when the plan declares a joint for every
design node, every PIECE built from those nodes must still appear in a declared pair by the
time the placer is asked to arrange them. A quantity of eight pistons is eight pieces that
each touch something, and a cap that keeps the first 128 pairs of 1063 is exactly how seven
of them stop touching anything.
"""

from __future__ import annotations

import make_assembly


class _Node:
    def __init__(self, node_id, node_type, name):
        self.id = node_id
        self.node_type = node_type
        self.name = name
        self.attributes = {"relationship_type": "bolted_joint"}


class _Edge:
    def __init__(self, source, target):
        self.source_node_id = source
        self.target_node_id = target


class _Piece:
    def __init__(self, key, authored_from=None):
        self.key = key
        self.authored_from = authored_from


def _engine_like(piston_count: int = 8):
    """One block, one crank, and `piston_count` pistons, every design node joined."""

    nodes = [
        _Node("node-block", "part", "Block"),
        _Node("node-crank", "part", "Crank"),
        _Node("node-piston", "part", "Piston"),
        _Node("iface-1", "interface", "crank-in-block"),
        _Node("iface-2", "interface", "piston-on-crank"),
    ]
    edges = [
        _Edge("iface-1", "node-block"),
        _Edge("iface-1", "node-crank"),
        _Edge("iface-2", "node-crank"),
        _Edge("iface-2", "node-piston"),
    ]

    class _Graph:
        pass

    graph = _Graph()
    graph.nodes = nodes
    graph.edges = edges

    pieces = [_Piece("node-block"), _Piece("node-crank"), _Piece("node-piston-01")] + [
        _Piece(f"piston-{index}", authored_from="node-piston-01")
        for index in range(2, piston_count + 1)
    ]
    return graph, pieces


def test_every_piece_of_a_repeated_part_keeps_a_joint():
    """The defect: 7 of 8 pistons lost their only declared joint to a count cap."""

    graph, pieces = _engine_like()

    pairs = make_assembly._piece_interface_pairs(graph, pieces)
    named = {key for pair in pairs for key in (pair["a"], pair["b"])}

    missing = [p.key for p in pieces if p.key not in named]
    assert missing == [], missing


def test_the_count_scales_with_the_pieces_not_the_nodes():
    """Eight pistons riding one crank is eight measurable joints, not one."""

    graph, pieces = _engine_like()

    pairs = make_assembly._piece_interface_pairs(graph, pieces)

    assert len([p for p in pairs if "piston" in p["a"] or "piston" in p["b"]]) == 8


def test_a_larger_quantity_does_not_start_dropping_pieces():
    """The failure was silent and scaled with quantity, so the guard has to scale too."""

    graph, pieces = _engine_like(piston_count=40)

    pairs = make_assembly._piece_interface_pairs(graph, pieces)
    named = {key for pair in pairs for key in (pair["a"], pair["b"])}

    assert all(p.key in named for p in pieces)


def test_the_bound_that_replaced_the_cap_admits_a_real_engine():
    """1063 pairs is what a V8 produces; a bound that refuses them recreates the defect."""

    kept = make_assembly._bounded_interface_pairs(
        [
            {
                "name": "rod-journal",
                "a": f"node-{index:04d}",
                "b": f"node-{index + 1:04d}",
                "relationship": "bolted_joint",
            }
            for index in range(1063)
        ]
    )

    assert len(kept) == 1063
