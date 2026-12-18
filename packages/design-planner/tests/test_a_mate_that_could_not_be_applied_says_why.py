"""A derived mate that fails to apply must say why, not vanish.

Measured 2026-08-06 on the unseen Geneva indexer, run 5:

    poses_derived_from_mates: ['node-e3409f62b98eec23']     one pose
    assembly_verification: verified_wrong -- 8 of 13 pairs share solid volume

Offline, on that same run's parts, keys and declared interface pairs, `derive_mates` returns
FIVE mates -- the mechanism's whole kinematic chain:

    Locking Disc   <-> Geneva Star Wheel  dia 15.0
    Engagement Pin <-> Geneva Star Wheel  dia  8.0
    Engagement Pin <-> Driver Crank       dia  8.0
    Driven Shaft   <-> Geneva Star Wheel  dia 15.0
    Driver Shaft   <-> Driver Crank       dia 15.0

Five identified, one applied, and the four that did not are unrecoverable from the run's own
record, because `_apply_derived_mates` swallows them:

    except Exception:  # noqa: BLE001 - one bad joint must not cost the placement
        continue

The comment is right that one bad joint must not cost the placement. It does not follow that
the joint should disappear. Two entirely different situations produce the identical silence:
an anchor that was never posed, and a solver that raised on the geometry. The first is a
sequencing problem -- place the anchor first and the mate works. The second is a geometry
problem and no amount of ordering fixes it. Deciding which without this record is guessing,
and this run is the fourth in a row where placement was the blocker.

Every other refusal in this pipeline now names its reason. This one does not, and it is the
one standing between a correct part list and a correct assembly.
"""

from __future__ import annotations

import make_assembly

POSE = {"translation_mm": [0.0, 0.0, 0.0], "rotation_quat": [1.0, 0.0, 0.0, 0.0]}


def _part(key, diameter, axis=(0.0, 0.0, 1.0), centre=(0.0, 0.0, 0.0)):
    return {
        "key": key,
        "mating_features": [
            {
                "kind": "bore",
                "axis": list(axis),
                "center_mm": list(centre),
                "diameter_mm": diameter,
            }
        ],
    }


def test_an_unposed_anchor_is_reported_not_swallowed():
    """A sequencing failure. The mate is fine; the anchor simply had no pose yet."""

    parts = [_part("shaft", 15.0), _part("hub", 15.0)]
    interfaces = [{"a": "shaft", "b": "hub"}]

    _poses, _derived, skipped = make_assembly._apply_derived_mates(
        {},  # neither part posed
        parts,
        interfaces,
    )

    assert skipped, "a mate that could not be applied left no trace"
    assert any("shaft" in entry for entry in skipped), skipped


def test_the_applied_mate_is_still_applied():
    """The behaviour that already worked must not change."""

    parts = [_part("shaft", 15.0), _part("hub", 15.0, centre=(0.0, 0.0, 10.0))]
    poses = {"shaft": dict(POSE)}

    updated, derived, _skipped = make_assembly._apply_derived_mates(
        poses, parts, [{"a": "shaft", "b": "hub"}]
    )

    assert derived == ["hub"]
    assert "hub" in updated


def test_nothing_skipped_reads_as_empty_not_absent():
    """An empty list means measured-and-none. Absence would mean the question was not asked."""

    parts = [_part("shaft", 15.0), _part("hub", 15.0)]
    poses = {"shaft": dict(POSE)}

    _updated, _derived, skipped = make_assembly._apply_derived_mates(
        poses, parts, [{"a": "shaft", "b": "hub"}]
    )

    assert skipped == []


def test_the_reasons_are_bounded():
    """This lands in a durable record; a 200-joint assembly must not write 200 lines."""

    parts = [_part(f"p{i}", 15.0) for i in range(80)]
    interfaces = [{"a": f"p{i}", "b": f"p{i + 1}"} for i in range(79)]

    _poses, _derived, skipped = make_assembly._apply_derived_mates({}, parts, interfaces)

    assert len(skipped) <= 32, len(skipped)
