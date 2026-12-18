"""`interface_count: 22` beside `declared_interfaces: []`, in the same record.

Measured 2026-08-07 on the unrestricted V8 run `a-complete-v8-engine-built-to-20260807-014607`.
Two copies of one fact, disagreeing, which is this repository's most-found bug:

    interface_count:       22
    declared_interfaces:   []

The assignment reads

    outcome.declared_interfaces = [
        dict(entry) for entry in interfaces if isinstance(entry, Mapping)
    ]

and `interfaces` holds pydantic graph NODES, which are not `Mapping`. So the comprehension
keeps nothing, for every run, always. A code comment elsewhere in this file already logged
the symptom on an earlier run -- "interface_nodes: 10 and zero interface records" -- and it
was still live.

The filter was hiding a second mistake rather than causing one. `_declared_interface_record`
consumes entries shaped `{"a", "b", "name", "relationship"}` -- resolved PAIRS -- and an
interface node carries none of those keys; its endpoints live in `graph.edges`. Had the
`isinstance` guard not been there, every entry would have been dropped by the `a`/`b` check
one function later anyway. The record has never held a declared interface.

`_interface_pairs` already performs exactly that edge walk, and at this point in the run the
design nodes are all that exist, so the plan's own declared pairs are what this field means.
"""

from __future__ import annotations

import make_assembly


class _Node:
    def __init__(self, node_id, node_type, name, relationship="bolted_joint"):
        self.id = node_id
        self.node_type = node_type
        self.name = name
        self.attributes = {"relationship_type": relationship}


class _Edge:
    def __init__(self, source, target):
        self.source_node_id = source
        self.target_node_id = target


class _Graph:
    nodes = [
        _Node("node-block", "part", "Block"),
        _Node("node-head", "part", "Head"),
        _Node("iface-1", "interface", "head-to-block"),
    ]
    edges = [_Edge("iface-1", "node-block"), _Edge("iface-1", "node-head")]


def _declared():
    graph = _Graph()
    part_ids = {n.id for n in graph.nodes if n.node_type == "part"}
    return make_assembly._interface_pairs(graph, part_ids)


def test_a_declared_interface_survives_into_the_record():
    """The defect: the field was empty on every run ever recorded."""

    record = make_assembly._declared_interface_record(_declared())

    assert record["declared_interfaces"], record


def test_the_count_and_the_list_agree():
    """22 beside [] is the two-copies-of-one-fact bug in its purest form."""

    declared = _declared()
    record = make_assembly._declared_interface_record(declared)

    assert record["interface_count"] == len(record["declared_interfaces"])


def test_the_relationship_reaches_the_record():
    """The graph knew `bolted_joint`. It reached the record as 'unspecified' once before."""

    record = make_assembly._declared_interface_record(_declared())

    assert record["declared_interfaces"][0]["relationship"] == "bolted_joint"


def test_a_raw_graph_node_records_nothing():
    """Proves the old assignment could never have worked, not merely that it did not.

    An interface node carries no `a`/`b`: its endpoints live in `graph.edges`. Passing the
    nodes themselves is rejected by the `a`/`b` check even without the `isinstance` guard
    that was masking it.
    """

    nodes = [n for n in _Graph.nodes if n.node_type == "interface"]

    assert make_assembly._declared_interface_record(nodes)["declared_interfaces"] == []
