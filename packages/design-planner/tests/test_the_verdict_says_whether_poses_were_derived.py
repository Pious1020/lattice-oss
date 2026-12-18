"""Every assembly verdict must say how many poses were derived rather than guessed.

Measured 2026-08-06. `poses_derived_from_mates` is written in exactly two places, both
failure branches -- when the interference run raises, and when a measured pair carries no
readable volume. The verdict a successful placement produces does not carry it at all.

So on the unseen Geneva indexer run the record read

    poses_derived_from_mates: None
    assembly_verification: verified_wrong -- 17 of 24 pairs share solid volume

and I read that `None` as "no mate was derived". It means "never recorded". Reconstructing
the run's own inputs afterwards -- its part keys, its retained measurements, its own declared
interface pairs -- derive_mates returns two:

    Engagement Pin <-> Driver Crank   dia 8.0
    Driver Shaft   <-> Driver Crank   dia 15.0

That misreading cost an entire investigation: I chased a key-space mismatch between node ids
and slugs, measured that all six declared endpoints were present in `applied_poses`, and only
then found the field was simply absent from this branch.

WHY IT MATTERS BEYOND MY MISTAKE. A derived pose and a proposed pose are different kinds of
claim. One is arithmetic from measured geometry; the other is a model's proposal that
interference then grades. A verdict that cannot distinguish them cannot be used to decide
whether placement needs better mates or better proposals -- which is exactly the question
every one of these runs has been asking.

This is the repository's second named bug class, from CLAUDE.md: "measurement runs, nobody
reads the result. Check the consumer exists." Here the measurement runs, the consumer exists,
and the verdict drops it on the floor.
"""

from __future__ import annotations

import make_assembly


def _verdict(**kwargs):
    return make_assembly._collision_verdict(
        [],
        pairs=kwargs.get("pairs", 4),
        planned=kwargs.get("planned", ()),
        stated_interference_fits=0,
    )


def test_the_clean_verdict_reports_derived_poses():
    """The branch every successful placement takes, and the one that omitted it."""

    verdict = make_assembly._collision_verdict(
        [],
        pairs=4,
        planned=(),
        stated_interference_fits=0,
        derived_parts=["driver-crank", "engagement-pin"],
    )

    assert verdict["poses_derived_from_mates"] == ["driver-crank", "engagement-pin"]


def test_none_derived_is_recorded_as_none_not_as_absence():
    """An empty list and a missing key are different claims.

    Absent means "this verdict does not say". Empty means "measured, and nothing derived".
    Reading the first as the second is the mistake this file exists to stop.
    """

    verdict = make_assembly._collision_verdict(
        [], pairs=4, planned=(), stated_interference_fits=0, derived_parts=[]
    )

    assert verdict["poses_derived_from_mates"] == []


def test_the_list_is_sorted_so_two_runs_can_be_compared():
    """An order that varies between runs cannot be diffed."""

    verdict = make_assembly._collision_verdict(
        [],
        pairs=4,
        planned=(),
        stated_interference_fits=0,
        derived_parts=["zeta", "alpha", "mu"],
    )

    assert verdict["poses_derived_from_mates"] == ["alpha", "mu", "zeta"]


def test_the_existing_verdict_fields_are_untouched():
    """The reason string and the counts are what a reader already relies on."""

    verdict = make_assembly._collision_verdict(
        [], pairs=7, planned=(), stated_interference_fits=0, derived_parts=[]
    )

    assert verdict["assembly_verification"] == "verified_correct"
    assert verdict["pairs_measured"] == 7
    assert "7 pairs measured in one frame" in verdict["assembly_verification_reason"]
