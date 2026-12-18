"""A declared joint plus two measured features is a Mate, not a guess.

Proven by hand on retained run-9 geometry before this existed: a cylinder block bore at
axis [0,0,1] centre [-150,-100,-105] diameter 92.0, and a liner bore at axis [0,0,1]
centre [0,0,75] diameter 92.0, gave

    cmp-liner  t = (-150, -100, -30)   q = (0, 1, 0, 0)

and the arithmetic checks: the liner's origin (0,0,75) rotated by q is (0,0,-75), plus t
is (-150,-100,-105), exactly the block's bore centre. Extended to all eight bores it
placed eight liners at four x positions per bank across two banks, 8 of 8 distinct, with
no model call at all.

Against that, the placement model has never arranged those liners correctly: run 7's best
was four overlapping pairs after two attempts and 512 seconds of interference measurement,
and runs 8 and 9 returned no verdict.

WHAT THIS FUNCTION IS FOR. Turning that hand-proof into something the run can use needs
one decision made honestly -- WHICH feature on A mates WHICH on B. Diameter agreement is
the signal that exists, and it is a signal rather than a proof: an engine is full of 11 mm
bolt holes. So the rule is stated and narrow, and a joint it cannot decide is REFUSED
rather than guessed, because a wrong mate places a part confidently in the wrong place and
that is worse than leaving it to the placer.
"""

from __future__ import annotations

import pytest

from design_planner.mate_derivation import derive_mates

BLOCK = {
    "key": "cmp-block",
    "mating_features": [
        {"kind": "bore", "axis": [0.0, 0.0, 1.0], "center_mm": [-150.0, -100.0, -105.0], "diameter_mm": 92.0},
        {"kind": "bore", "axis": [0.0, 0.0, 1.0], "center_mm": [-50.0, -100.0, -105.0], "diameter_mm": 92.0},
        {"kind": "bore", "axis": [0.0, 0.0, 1.0], "center_mm": [0.0, 0.0, -200.0], "diameter_mm": 11.0},
    ],
}
LINER = {
    "key": "cmp-liner",
    "mating_features": [
        {"kind": "bore", "axis": [0.0, 0.0, 1.0], "center_mm": [0.0, 0.0, 75.0], "diameter_mm": 92.0},
    ],
}
BOLT = {
    "key": "cmp-bolt",
    "mating_features": [
        {"kind": "cylinder", "axis": [0.0, 0.0, 1.0], "center_mm": [0.0, 0.0, 30.0], "diameter_mm": 11.0},
    ],
}
PLATE = {"key": "cmp-plate", "mating_features": []}


def test_a_joint_between_matching_features_becomes_a_mate():
    """The measured case, as code."""

    mates = derive_mates(
        [BLOCK, LINER], [{"a": "cmp-block", "b": "cmp-liner", "relationship": "press_fit"}]
    )

    assert len(mates) == 1
    mate = mates[0]
    assert mate.a_component == "cmp-block"
    assert mate.b_component == "cmp-liner"
    assert mate.a_feature["diameter_mm"] == 92.0
    assert mate.b_feature["diameter_mm"] == 92.0


def test_the_diameter_decides_which_feature_pairs():
    """A block holds 92 mm bores and 11 mm bolt holes; an 11 mm bolt belongs in one of them."""

    mates = derive_mates(
        [BLOCK, BOLT], [{"a": "cmp-block", "b": "cmp-bolt", "relationship": "bolted"}]
    )

    assert len(mates) == 1
    assert mates[0].a_feature["diameter_mm"] == 11.0


def test_a_joint_with_no_matching_diameter_is_refused_not_guessed():
    """A wrong mate places a part confidently in the wrong place.

    That is worse than no mate: the placer would at least have been corrected by the
    interference measurement, and a derived pose is trusted.
    """

    odd = {"key": "cmp-odd", "mating_features": [
        {"kind": "bore", "axis": [0.0, 0.0, 1.0], "center_mm": [0.0, 0.0, 0.0], "diameter_mm": 7.5}
    ]}

    assert derive_mates([BLOCK, odd], [{"a": "cmp-block", "b": "cmp-odd"}]) == []


def test_a_part_with_no_measured_feature_is_refused():
    """Most parts are plates. A joint to one cannot be derived and must not be invented."""

    assert derive_mates([BLOCK, PLATE], [{"a": "cmp-block", "b": "cmp-plate"}]) == []


def test_an_ambiguous_joint_is_refused():
    """Two candidate pairings and no way to choose is not a mate.

    The block has two 92 mm bores in this fixture. A single liner could seat in either,
    and picking the first would be a coin toss wearing a derivation's authority.
    """

    mates = derive_mates(
        [BLOCK, LINER], [{"a": "cmp-block", "b": "cmp-liner"}], allow_ambiguous=False
    )

    assert mates == []


def test_occurrences_take_distinct_features_when_the_counts_agree():
    """Eight liners and eight bores is a bijection, not a choice.

    Measured: the block carries eight 92 mm bores at distinct centres and the design
    declares eight liner occurrences, so each occurrence takes its own bore and no two
    liners can collide.
    """

    block = {
        "key": "cmp-block",
        "mating_features": [
            {"kind": "bore", "axis": [0.0, 0.0, 1.0], "center_mm": [x, y, -105.0], "diameter_mm": 92.0}
            for x in (-150.0, -50.0, 50.0, 150.0)
            for y in (-100.0, 100.0)
        ],
    }
    liners = [dict(LINER, key=f"cmp-liner-{i}") for i in range(1, 9)]
    interfaces = [{"a": "cmp-block", "b": f"cmp-liner-{i}"} for i in range(1, 9)]

    mates = derive_mates([block, *liners], interfaces)

    assert len(mates) == 8
    centres = {tuple(m.a_feature["center_mm"]) for m in mates}
    assert len(centres) == 8, "two liners were sent to the same bore"


@pytest.mark.parametrize(
    "interfaces",
    [
        [{"a": "cmp-block"}],
        [{"b": "cmp-liner"}],
        [{"a": "cmp-block", "b": "cmp-missing"}],
        ["not a mapping"],
    ],
)
def test_a_malformed_joint_is_skipped_not_raised(interfaces):
    """This runs inside a completed assembly; raising loses everything measured."""

    assert derive_mates([BLOCK, LINER], interfaces) == []
