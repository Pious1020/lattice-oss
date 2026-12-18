"""One unusable string in an advisory list must not discard every good placement.

Measured 2026-08-06: a V8 authored 94 parts, every one with verified geometry, and
the assembly produced nothing because the placement model wrote a note into an
identifier -- "Override Intake Valves order if needed" glued onto a node id. All 94
placements were fine. Two attempts, both rejected whole, `assembly_verification:
not_attempted`, two hours of authoring discarded by one string in a hint.

That was fixed for `assembly_order`, which now drops unusable entries. This file
covers the two things that fix left behind.

FIRST: `initially_installed` still refuses the WHOLE placement for one bad entry.
The stated reason is real -- `build_assemblability_plan` raises when the list is
empty, because a starting point cannot be inferred from geometry -- but it only
holds when dropping would leave nothing. A list of three naming two real parts and
one note has a perfectly good starting point in it, and rejecting all 163
placements to punish the third is the same failure the assembly_order fix was
written for.

SECOND: the drop is silent. `dropped_order_entries` is written by the validator and
read by nothing: it is absent from the verdict `make_assembly` serialises, which
carries `initially_installed` and `assembly_order` but not the entries removed from
them, and it appears in zero retained artifacts. Its own comment says "the drop is
recorded rather than silent, because an order that quietly shrinks reads as an order
the model got right" -- which describes a state that is not the state.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from design_planner.spatial_placement import PartPlacement, SpatialPlacement


def _placement(key: str) -> PartPlacement:
    return PartPlacement(
        part_key=key,
        part_name=key,
        translation_mm=[0.0, 0.0, 0.0],
        datum="part_centroid",
        basis="derived",
        derivation="origin 0.0 + 0.0 = 0.0",
    )


NOTE = "node-d1b89fcd033d9b42-05Override Intake Valves order if needed"


def test_one_note_in_the_starting_set_does_not_reject_every_placement():
    """Two real starting parts and one note still name a starting point."""

    placement = SpatialPlacement(
        placements=[_placement("node-a"), _placement("node-b")],
        initially_installed=["node-a", NOTE],
        assembly_order=["node-b"],
    )

    assert placement.initially_installed == ["node-a"]
    assert len(placement.placements) == 2


def test_the_starting_set_still_refuses_when_nothing_usable_remains():
    """The fence stays up where its reason applies.

    `build_assemblability_plan` raises when the starting set is empty, so a
    placement that names NO real starting part must refuse here rather than fail
    later with a less specific message.
    """

    with pytest.raises(ValidationError, match="initially_installed"):
        SpatialPlacement(
            placements=[_placement("node-a")],
            initially_installed=[NOTE],
            assembly_order=["node-a"],
        )


def test_a_dropped_starting_entry_is_recorded_not_swallowed():
    """A starting set that quietly shrinks reads as one the model got right."""

    placement = SpatialPlacement(
        placements=[_placement("node-a"), _placement("node-b")],
        initially_installed=["node-a", NOTE],
        assembly_order=["node-b"],
    )

    assert placement.dropped_initial_entries == [NOTE]


def test_the_dropped_order_entries_reach_the_verdict():
    """Written by the validator, read by nobody, is not a record.

    Measured: `dropped_order_entries` appears in zero retained artifacts, and the
    verdict `make_assembly` builds carries `initially_installed` and
    `assembly_order` without it.
    """

    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    import make_assembly

    placement = SpatialPlacement(
        placements=[_placement("node-a"), _placement("node-b")],
        initially_installed=["node-a"],
        assembly_order=["node-b", NOTE],
    )
    assert placement.dropped_order_entries == [NOTE]

    verdict = make_assembly._ordering_record(placement)

    assert verdict["dropped_order_entries"] == [NOTE]
    assert verdict["initially_installed"] == ["node-a"]
    assert verdict["assembly_order"] == ["node-b"]


def test_a_clean_placement_records_no_drops():
    """Silence when nothing was dropped, so a non-empty list always means something."""

    placement = SpatialPlacement(
        placements=[_placement("node-a"), _placement("node-b")],
        initially_installed=["node-a"],
        assembly_order=["node-b"],
    )

    assert placement.dropped_order_entries == []
    assert placement.dropped_initial_entries == []
