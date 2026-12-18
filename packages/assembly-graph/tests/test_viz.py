"""Tests for Mermaid visualization generators."""

from __future__ import annotations

from design_state import Component, Frame, Interface, Mate, MateSide, PartSpec, Transform
from assembly_graph.viz import dep_graph_mermaid, frame_tree_mermaid


def test_empty_entities():
    """Empty list of entities should produce a minimal valid graph TD."""
    assert dep_graph_mermaid([]) == "graph TD"
    assert frame_tree_mermaid([]) == "graph TD"


def test_dep_graph_mermaid_shapes_and_edges():
    """Test that dep_graph_mermaid correctly styles nodes by prefix and maps edges."""
    cmp = Component(
        id="cmp-bracket",
        name="Main Bracket",
        kind="reference",
        interfaces=["ifc-hole"],
    )
    ifc = Interface(
        id="ifc-hole",
        component="cmp-bracket",
        kind="hole_pattern",
        frame="frm-hole",
        stable_key="lib/hole",
    )
    spec = PartSpec(
        id="spec-bracket",
        component="cmp-bracket",
        description="Bracket specs",
        must_satisfy_interfaces=["ifc-hole"],
    )
    mate = Mate(
        id="mate-bolt",
        kind="hole_pattern_align",
        a=MateSide(component="cmp-bracket", interface="ifc-hole"),
        b=MateSide(component="cmp-bolt", interface="ifc-thread"),
    )
    
    # We pass these entities to dep_graph_mermaid
    entities = [cmp, ifc, spec, mate]
    res = dep_graph_mermaid(entities)
    
    # Let's verify the output structure
    lines = res.splitlines()
    assert lines[0] == "graph TD"
    
    # Verify node declarations exist with appropriate shapes
    # cmp-bracket -> stadium ([...])
    # ifc-hole -> hexagon {{...}}
    # spec-bracket -> subroutine [[...]]
    # mate-bolt -> circle ((...))
    assert '    "cmp-bracket"(["Main Bracket"])' in lines
    assert '    "ifc-hole"{{"lib/hole"}}' in lines
    assert '    "spec-bracket"[["Bracket specs"]]' in lines
    assert '    "mate-bolt"(("hole_pattern_align"))' in lines
    
    # Verify edges (from depends_on)
    # Component cmp-bracket depends on its interfaces: ["ifc-hole"]
    assert '    "cmp-bracket" --> "ifc-hole"' in lines
    # Interface ifc-hole depends on its frame: "frm-hole" (but frm-hole is not in entities, so no edge)
    # PartSpec spec-bracket depends on must_satisfy_interfaces: ["ifc-hole"]
    assert '    "spec-bracket" --> "ifc-hole"' in lines
    # Mate mate-bolt depends on a.component, a.interface, b.component, b.interface.
    # From these, cmp-bracket and ifc-hole are in entities, so we should see edges to them.
    assert '    "mate-bolt" --> "cmp-bracket"' in lines
    assert '    "mate-bolt" --> "ifc-hole"' in lines
    # cmp-bolt and ifc-thread are not in entities, so no edges to them.
    assert '    "mate-bolt" --> "cmp-bolt"' not in lines


def test_frame_tree_mermaid():
    """Test that frame_tree_mermaid correctly visualizes the parent-child relationships and transforms."""
    world = Frame(id="frm-world", name="World Frame")
    child1 = Frame(
        id="frm-child1",
        name="Child 1",
        parent="frm-world",
        transform_to_parent="xf-c1-to-w",
    )
    child2 = Frame(
        id="frm-child2",
        name="Child 2",
        parent="frm-world",
    )
    # A transform entity
    xf = Transform(id="xf-c1-to-w")

    entities = [world, child1, child2, xf]
    res = frame_tree_mermaid(entities)
    
    lines = res.splitlines()
    assert lines[0] == "graph TD"
    
    # Check node definitions
    assert '    "frm-child1"["Child 1"]' in lines
    assert '    "frm-child2"["Child 2"]' in lines
    assert '    "frm-world"["World Frame"]' in lines
    
    # Check parent -> child edges and transform labels
    assert '    "frm-world" -->|"xf-c1-to-w"| "frm-child1"' in lines
    assert '    "frm-world" --> "frm-child2"' in lines
