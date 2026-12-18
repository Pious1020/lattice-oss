"""A second mate on the same part silently overwrites the first, breaking that joint.

Measured 2026-08-06 while replaying the unseen Geneva indexer through `_apply_derived_mates`:

    derived: ['Driver Shaft', 'Geneva Star Wheel', 'Geneva Star Wheel',
              'Driver Crank', 'Geneva Star Wheel', 'Driver Crank']

The star wheel appears THREE times and the crank twice. Each entry is a separate mate writing
`updated[mate.b_component]`, so the last one wins and the earlier two are discarded without a
word. Those earlier mates were real joints -- the star wheel mates its keyed hub to the driven
shaft, its slot to the engagement pin, and its face to the locking disc -- and two of the
three are quietly violated by the pose that survives.

THIS IS THE PART OF THE PROBLEM A SOLVER EXISTS TO HANDLE. `assembly_graph.solve_assembly`
chains transforms through a mate graph and can satisfy several constraints on one body;
`solve_mate` places B from A alone and cannot. Until the solver is on this path, a part with
two joints can only honour one of them.

WHAT THIS FIXES IS NOT THAT. It is the SILENCE. First mate wins, deterministically, and every
later mate on an already-derived part is recorded as skipped with its reason. An
over-constrained part then appears in the run's own record instead of being invisible, which
is the difference between "this assembly needs a solver" and "this assembly is inexplicably
wrong" -- and the first four Geneva runs could not tell those apart.

Ordering is by the mate list, which `derive_mates` already sorts deterministically, so the
winner is the same on every run and two runs can be compared.
"""

from __future__ import annotations

import make_assembly

POSE = {"translation_mm": [0.0, 0.0, 0.0], "rotation_quat": [1.0, 0.0, 0.0, 0.0]}


def _part(key, *diameters):
    return {
        "key": key,
        "mating_features": [
            {
                "kind": "bore",
                "axis": [0.0, 0.0, 1.0],
                "center_mm": [0.0, 0.0, float(i)],
                "diameter_mm": float(d),
            }
            for i, d in enumerate(diameters)
        ],
    }


def _two_joints_on_one_part():
    """A hub mated to a shaft AND to a pin -- the star wheel's real situation."""

    parts = [
        _part("shaft", 15.0),
        _part("pin", 8.0),
        _part("hub", 15.0, 8.0),
    ]
    interfaces = [{"a": "shaft", "b": "hub"}, {"a": "pin", "b": "hub"}]
    poses = {"shaft": dict(POSE), "pin": dict(POSE)}
    return poses, parts, interfaces


def test_a_part_is_derived_once():
    """The defect: three mates wrote the star wheel's pose and two vanished."""

    poses, parts, interfaces = _two_joints_on_one_part()

    _updated, derived, _skipped = make_assembly._apply_derived_mates(
        poses, parts, interfaces
    )

    assert len(derived) == len(set(derived)), derived


def test_the_second_mate_is_recorded_not_dropped():
    """An over-constrained part must appear in the record, not disappear from it."""

    poses, parts, interfaces = _two_joints_on_one_part()

    _updated, _derived, skipped = make_assembly._apply_derived_mates(
        poses, parts, interfaces
    )

    assert skipped, "a mate that lost to an earlier one left no trace"
    assert any("already derived" in entry for entry in skipped), skipped


def test_the_first_mate_wins_and_it_is_deterministic():
    """Two runs of the same assembly must derive the same pose, or nothing is comparable."""

    first = make_assembly._apply_derived_mates(*_two_joints_on_one_part())
    second = make_assembly._apply_derived_mates(*_two_joints_on_one_part())

    assert first[1] == second[1]
    assert first[0]["hub"] == second[0]["hub"]


def test_a_single_joint_still_derives():
    """The path that already worked is untouched."""

    parts = [_part("shaft", 15.0), _part("hub", 15.0)]
    poses = {"shaft": dict(POSE)}

    _updated, derived, skipped = make_assembly._apply_derived_mates(
        poses, parts, [{"a": "shaft", "b": "hub"}]
    )

    assert derived == ["hub"]
    assert skipped == []
