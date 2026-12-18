"""Tests for tolerance stackup along mate chains."""

import pytest
from design_state import Interface, Mate, MateSide
from assembly_graph.tolerance import mate_tolerance, chain_stackup, find_chain

def test_tolerance_chain():
    # Interfaces dictionary is not strictly used by current mate_tolerance defaults,
    # but we provide it as per signature.
    interfaces = {
        "ifc-1": Interface(
            id="ifc-1",
            component="A",
            kind="plane_contact",
            frame="frame1",
            stable_key="A/ifc-1"
        ),
        "ifc-2": Interface(
            id="ifc-2",
            component="B",
            kind="plane_contact",
            frame="frame2",
            stable_key="B/ifc-2"
        ),
        "ifc-3": Interface(
            id="ifc-3",
            component="B",
            kind="thread",
            frame="frame3",
            stable_key="B/ifc-3"
        ),
        "ifc-4": Interface(
            id="ifc-4",
            component="C",
            kind="thread",
            frame="frame4",
            stable_key="C/ifc-4"
        ),
    }
    
    m1 = Mate(
        id="mate-1",
        kind="plane_on_plane",
        a=MateSide(component="A", interface="ifc-1"),
        b=MateSide(component="B", interface="ifc-2"),
        params={}
    )
    
    # We bypass pydantic validation for params holding a string just for test
    m2 = Mate(
        id="mate-2",
        kind="hole_pattern_align",
        a=MateSide(component="B", interface="ifc-3"),
        b=MateSide(component="C", interface="ifc-4"),
        params={}
    )
    m2.params["screw_thread"] = "M3"  # force string bypassing init validation if needed

    mates = [m1, m2]

    # Test mate_tolerance
    tol1 = mate_tolerance(m1, interfaces)
    assert tol1 == 0.05
    
    tol2 = mate_tolerance(m2, interfaces)
    # clearance_hole("M3") -> 3.4 (normal fit)
    # THREADS["M3"][0] -> 3.0
    # slop = (3.4 - 3.0) / 2 = 0.2
    assert pytest.approx(tol2) == 0.2
    
    # Test find_chain
    chain = find_chain(mates, "A", "C")
    assert len(chain) == 2
    assert chain[0].id == "mate-1"
    assert chain[1].id == "mate-2"
    
    # Test unreachable
    with pytest.raises(ValueError, match="Unreachable pair"):
        find_chain(mates, "A", "D")
        
    # Test chain_stackup
    stackup = chain_stackup(chain, interfaces)
    assert pytest.approx(stackup["total_mm"]) == 0.25
    assert len(stackup["per_mate"]) == 2
    assert pytest.approx(stackup["per_mate"][0]) == 0.05
    assert pytest.approx(stackup["per_mate"][1]) == 0.20
