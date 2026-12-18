"""A part with no declared interface is a planning gap, and nothing counted it.

`universal_prompt` already instructs: "Add an interface node for each pair of parts that
actually touch or transmit load or motion." Measured 2026-08-06 on the unseen Geneva
indexer, run 8, the plan declared SIX interfaces across SEVENTEEN parts.

A Geneva indexer has no free-floating parts. Every one of those seventeen touches something
-- a shaft in a bearing, a key in a keyway, a bolt through a plate, a circlip in a groove.
Six is not a description of that mechanism; it is a fraction of it.

WHY IT MATTERS EXACTLY. A pose is derived only where a joint is DECLARED and both sides
carry a measured feature of agreeing diameter. Measured on that run:

    6 declared interfaces  ->  3 mates derived
    all 28 possible pairs  ->  7 mates derivable

So under-declaration directly halves what can be derived, and the parts left over keep
model-proposed poses that interference then grades. Nineteen of twenty overlaps in that run
were "on pairs never planned to touch" -- which is what a proposal looks like when it is
wrong.

Deriving from all pairs instead is NOT the fix and would be worse: matching any two agreeing
diameters would mate the driven shaft to the driver shaft's bearing. The declared interface
is what makes a diameter match a JOINT rather than a coincidence of size.

So the gap is in the plan, and the plan was never measured against its own instruction. This
counts it. A part touching nothing is not proof of a bad plan -- a spare, a shim or a loose
cover legitimately touches nothing -- so this reports rather than refuses, in the same spirit
as every other honest verdict here.
"""

from __future__ import annotations

import make_assembly


def test_parts_with_no_declared_interface_are_counted():
    """The defect: 6 interfaces for 17 parts, and no number said so."""

    orphans = make_assembly._parts_without_declared_interface(
        ["shaft", "hub", "key", "plate"],
        [{"a": "shaft", "b": "hub"}],
    )

    assert orphans == ["key", "plate"]


def test_a_fully_connected_plan_reports_none():
    """The shape a complete plan has, so the count means something when it is zero."""

    orphans = make_assembly._parts_without_declared_interface(
        ["shaft", "hub"],
        [{"a": "shaft", "b": "hub"}],
    )

    assert orphans == []


def test_the_order_is_stable():
    """Two runs of the same plan must produce the same list or nothing is comparable."""

    parts = ["zeta", "alpha", "mu"]

    assert make_assembly._parts_without_declared_interface(parts, []) == [
        "alpha",
        "mu",
        "zeta",
    ]


def test_an_interface_naming_an_unknown_part_does_not_hide_an_orphan():
    """A dangling endpoint must not be read as coverage for a part that has none."""

    orphans = make_assembly._parts_without_declared_interface(
        ["shaft", "hub"],
        [{"a": "shaft", "b": "ghost"}],
    )

    assert orphans == ["hub"]


def test_a_malformed_interface_never_raises():
    """This runs while assembling a verdict; raising would cost the whole record."""

    orphans = make_assembly._parts_without_declared_interface(
        ["shaft"],
        [{"a": None}, "not a mapping", {}],
    )

    assert orphans == ["shaft"]
