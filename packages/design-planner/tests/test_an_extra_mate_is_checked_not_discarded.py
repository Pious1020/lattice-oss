"""A second mate on a placed body is a CHECK. Measure it; do not just record it as skipped.

`assembly_graph.solve_assembly` says so in the message it raises:

    component {b} already placed (over-constrained; extra mates must be checks, not
    placements)

`ab178bbf7` made the first mate win and recorded the rest, which stopped a later mate
silently overwriting an earlier joint. It left them as an absence: "already derived by an
earlier mate" says a joint was not applied, and nothing says whether the pose that DID win
happens to satisfy it anyway.

That distinction is the whole verdict. Measured 2026-08-06 on the unseen Geneva indexer, run
7, the star wheel was derived three times -- its keyed hub to the driven shaft, its slot to
the engagement pin, its face to the locking disc. One of those placements survived. Whether
the other two are still met is a fact about geometry that nobody was computing, and the goal
requires every claim to be proven or refused for a stated reason. "Not applied" is neither.

A check is cheap: solve the mate as if it were a placement and compare the pose it demands
against the pose the body actually has. Agreement within tolerance means the joint is
satisfied by the surviving placement -- common in a real mechanism, where a shaft through a
hub and a key into that same hub imply each other. Disagreement is a measured violation with
a distance attached.

TOLERANCE. `DIAMETER_TOLERANCE_MM` is 0.5 for deciding two features are the same size. The
same figure bounds agreement here: a joint whose demanded origin sits within half a
millimetre of the actual one is met to the precision this pipeline measures anything.
"""

from __future__ import annotations

import make_assembly

POSE = {"translation_mm": [0.0, 0.0, 0.0], "rotation_quat": [1.0, 0.0, 0.0, 0.0]}


def _part(key, *features):
    return {
        "key": key,
        "mating_features": [
            {
                "kind": "bore",
                "axis": list(axis),
                "center_mm": list(centre),
                "diameter_mm": float(diameter),
            }
            for diameter, axis, centre in features
        ],
    }


Z = (0.0, 0.0, 1.0)


def _consistent():
    """Two joints on one hub that imply the same pose -- a shaft and a key in one bore."""

    hub = _part("hub", (15.0, Z, (0.0, 0.0, 0.0)), (15.0, Z, (0.0, 0.0, 0.0)))
    shaft = _part("shaft", (15.0, Z, (0.0, 0.0, 0.0)))
    key = _part("key", (15.0, Z, (0.0, 0.0, 0.0)))
    poses = {"shaft": dict(POSE), "key": dict(POSE)}
    return poses, [shaft, key, hub], [{"a": "shaft", "b": "hub"}, {"a": "key", "b": "hub"}]


def _contradictory():
    """Two joints demanding the hub sit 50 mm apart. One of them is violated."""

    hub = _part("hub", (15.0, Z, (0.0, 0.0, 0.0)), (15.0, Z, (0.0, 0.0, 0.0)))
    shaft = _part("shaft", (15.0, Z, (0.0, 0.0, 0.0)))
    key = _part("key", (15.0, Z, (0.0, 0.0, 0.0)))
    poses = {
        "shaft": dict(POSE),
        "key": {"translation_mm": [0.0, 0.0, 50.0], "rotation_quat": [1.0, 0.0, 0.0, 0.0]},
    }
    return poses, [shaft, key, hub], [{"a": "shaft", "b": "hub"}, {"a": "key", "b": "hub"}]


def test_a_consistent_extra_mate_is_reported_satisfied():
    """A shaft and a key through one bore imply each other; that must not read as a failure."""

    _updated, _derived, skipped = make_assembly._apply_derived_mates(*_consistent())

    assert any("satisfied" in entry for entry in skipped), skipped


def test_a_contradictory_extra_mate_is_reported_violated_with_a_distance():
    """The case that matters: a joint the surviving placement does not meet."""

    _updated, _derived, skipped = make_assembly._apply_derived_mates(*_contradictory())

    violated = [entry for entry in skipped if "violated" in entry]
    assert violated, skipped
    assert "50" in violated[0], violated


def test_the_placement_itself_is_unchanged_either_way():
    """A check must never move a body. First mate still wins, both times."""

    consistent = make_assembly._apply_derived_mates(*_consistent())
    contradictory = make_assembly._apply_derived_mates(*_contradictory())

    assert consistent[1] == ["hub"]
    assert contradictory[1] == ["hub"]
    assert consistent[0]["hub"] == contradictory[0]["hub"]


def test_a_single_joint_still_records_nothing():
    """No extra mate, no check, no noise."""

    parts = [_part("shaft", (15.0, Z, (0.0, 0.0, 0.0))), _part("hub", (15.0, Z, (0.0, 0.0, 0.0)))]

    _updated, derived, skipped = make_assembly._apply_derived_mates(
        {"shaft": dict(POSE)}, parts, [{"a": "shaft", "b": "hub"}]
    )

    assert derived == ["hub"]
    assert skipped == []
