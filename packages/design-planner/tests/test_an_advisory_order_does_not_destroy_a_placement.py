"""One unusable entry in an advisory list must not discard 94 placed parts.

Measured 2026-08-06 on a live V8 run. Ninety-four parts authored, every one with
verified geometry, and the assembly produced nothing:

    spatial placement failed after 2 attempts: 1 validation error for
    SpatialPlacement. Value error, assembly_order names unplaced parts:
    ['node-d1b89fcd033d9b42-05Override Intake Valves order if needed']

The placement model wrote a note into an identifier -- "Override Intake Valves
order if needed" glued onto a node id. Every one of the ninety-four placements
was fine. The whole placement was rejected, twice, and the run reported
`assembly_verification: not_attempted` after two hours of authoring.

`assembly_order` is a HINT about sequence. `initially_installed` is not: the
assemblability planner raises when it is empty, because a starting point cannot
be inferred from geometry. So the two are treated differently on purpose -- an
unusable entry in the hint is dropped and recorded, an unusable entry in the
load-bearing list still refuses.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from design_planner.spatial_placement import PartPlacement, SpatialPlacement


def _placement(key: str) -> PartPlacement:
    return PartPlacement(
        part_key=key,
        part_name=key.replace("-", " ").title(),
        translation_mm=[0.0, 0.0, 0.0],
        datum="part_min_corner",
        basis="stated",
        derivation="the request places it at the origin",
    )


def test_an_unusable_order_entry_is_dropped_not_fatal():
    """The parts survive; the entry that named nothing does not."""

    placement = SpatialPlacement(
        placements=[_placement("block"), _placement("piston")],
        assembly_order=[
            "block",
            "node-d1b89fcd033d9b42-05Override Intake Valves order if needed",
            "piston",
        ],
    )

    assert [p.part_key for p in placement.placements] == ["block", "piston"]
    # The hint keeps the entries that name real parts, in order.
    assert placement.assembly_order == ["block", "piston"]
    # And says what it could not use, so a reader is not told the model agreed.
    assert placement.dropped_order_entries == [
        "node-d1b89fcd033d9b42-05Override Intake Valves order if needed"
    ]


def test_a_load_bearing_reference_still_refuses():
    """A starting set naming NOTHING placed is fatal, because it cannot be inferred.

    NARROWED 2026-08-06, and the reason it was safe to narrow is recorded here.

    This asserted that ANY bad entry in `initially_installed` refuses the whole
    placement. The justification in the source is specific: `build_assemblability_plan`
    raises when the starting set is EMPTY, because a starting point cannot be inferred
    from geometry. That justifies refusing a set which names nothing real. It does not
    justify refusing one that names two real parts and a note, which still contains a
    perfectly good starting point -- and refusing it discards every verified placement
    in the run, which is the exact failure the `assembly_order` drop above exists to
    prevent: 94 parts, all geometry verified, lost to one unusable string.

    The other half of why the wholesale refusal was defensible: a drop would have been
    invisible. `dropped_order_entries` was written by the validator and read by nothing.
    Both drops now reach the verdict `make_assembly` serialises, so a shrunken starting
    set is visible to a reader rather than silently accepted. Narrowing without that
    would have traded a loud failure for a quiet one.
    """

    with pytest.raises(ValidationError, match="no starting point"):
        SpatialPlacement(
            placements=[_placement("block")],
            initially_installed=["a part that was never placed"],
        )


def test_a_partly_unusable_starting_set_keeps_the_parts_it_names():
    """The narrowed rule, asserted directly rather than implied by its exception."""

    placement = SpatialPlacement(
        placements=[_placement("block"), _placement("piston")],
        initially_installed=["block", "a part that was never placed"],
    )

    assert placement.initially_installed == ["block"]
    assert placement.dropped_initial_entries == ["a part that was never placed"]
    assert [p.part_key for p in placement.placements] == ["block", "piston"]


def test_a_repeated_order_entry_still_refuses():
    """Dropping the unusable must not quietly also accept the contradictory."""

    with pytest.raises(ValidationError, match="repeat"):
        SpatialPlacement(
            placements=[_placement("block"), _placement("piston")],
            assembly_order=["block", "block"],
        )


# --- the last raise: a duplicated part must not discard the assembly -----------


def test_a_part_placed_twice_keeps_its_first_pose():
    """Measured 2026-08-06 on V8 run 8, which authored 195 pieces and measured nothing:

        placement unavailable: spatial placement failed after 2 attempts:
        Value error, placement must not position a part twice

        70/195 parts PUBLISHED · 192/195 geometry verified · $1.8593
        assembly verification: not_attempted

    192 verified solids and no verdict, because one key appeared twice. That is the third
    time tonight a single malformed element in a placement response discarded a whole run,
    after the ordering identifier and the truncated body id.

    DROPPING THE PART IS NOT THE ANSWER, and that is why this keeps a pose rather than
    removing the entry. `PlacementUnavailable` documents it: positioning some parts and
    leaving others at the origin stacks every unplaced solid on top of the next, and an
    interference check on that reports collisions that are artifacts of the missing
    placement rather than properties of the design.

    So the first pose wins, deterministically. If it is the wrong one of the two, the
    interference measurement says so and the feedback retry corrects it -- which is a
    measured loop that removed 98.7% of overlaps in one pass. A verdict that can be
    corrected beats no verdict at all.
    """

    placement = SpatialPlacement(
        placements=[
            _placement("block"),
            _placement("piston"),
            _placement("block"),
        ],
    )

    keys = [p.part_key for p in placement.placements]
    assert keys == ["block", "piston"], f"expected the first pose kept, got {keys}"
    assert placement.dropped_duplicate_entries == ["block"]


def test_a_clean_placement_records_no_duplicate():
    """Silence when nothing was dropped, so a non-empty list always means something."""

    placement = SpatialPlacement(
        placements=[_placement("block"), _placement("piston")],
    )

    assert placement.dropped_duplicate_entries == []


def test_the_kept_pose_is_the_first_one_not_an_arbitrary_one():
    """Deterministic, because an assembly that varies run to run cannot be audited."""

    first = _placement("block")
    first.translation_mm = [1.0, 2.0, 3.0]
    second = _placement("block")
    second.translation_mm = [99.0, 99.0, 99.0]

    placement = SpatialPlacement(placements=[first, _placement("piston"), second])

    kept = next(p for p in placement.placements if p.part_key == "block")
    assert kept.translation_mm == [1.0, 2.0, 3.0]


def test_a_placement_of_nothing_but_duplicates_still_refuses():
    """One real part must survive, or there is no assembly to measure."""

    with pytest.raises(ValidationError):
        SpatialPlacement(placements=[])
