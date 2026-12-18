"""A derived pose is presented as measured, and one of its three axes is a default.

`solve_mate`'s own docstring, `assembly_graph/mates.py:46-49`:

    **concentric** -- aligns the z-axes of both interfaces ... and locks their XY origins
    together but does NOT constrain the axial offset. ``axial_offset_mm`` (default 0)
    translates B along A's interface normal after alignment.

And `make_assembly._mate_operands` builds:

    Mate(id=f"mate-{index}", kind="concentric",
         a={"component": ..., "interface": ifc_a.id},
         b={"component": ..., "interface": ifc_b.id})

with NO `params` at all, so `mate.params.get("axial_offset_mm", 0.0)` returns 0.0 for every
derived mate this system has ever produced. Grepped whole-repository: `axial_offset_mm`
occurs only inside `assembly-graph`, never at a caller.

So every one of the 54 derived poses across the retained corpus places body B with its
feature centre coincident with A's ALONG THE AXIS. A shaft in a bore is centred on that bore
whether or not that is where it belongs, and the artifact presents that axis exactly like the
two that were solved from measured geometry.

THE GOAL IS WHY THIS IS A DEFECT RATHER THAN A DETAIL. "Every published claim either proven
against measured geometry or explicitly refused for a stated reason." A pose is a claim about
where a part sits. Two of its axes are derived from measured features; the third is a
default, and nothing anywhere says so. A reader auditing `poses_derived_from_mates` is told
those parts were placed by derivation, which is true, and not told that a third of each
placement was assumed, which is also true.

It is a live candidate cause too: 12 of 14 skipped mates across the corpus violate a SECOND
declared joint by 8 to 102 mm, median 51.3, and an unmeasured axial position is exactly the
error shape that produces.

WHAT THIS DELIBERATELY DOES NOT DO IS GUESS THE OFFSET. Seating a shaft correctly needs the
feature EXTENT -- hole depth, cylinder length -- which the projection at
`generated_cad.py:5716` drops, keeping axis, centre and diameter only. And even with extents,
whether a shaft seats flush, centred or proud is an intent question geometry does not answer.
Stating the assumption is honest; inventing a number would be the thing this whole project
exists to refuse.
"""

from __future__ import annotations

import make_assembly


def test_a_run_that_derived_poses_states_the_assumption():
    """The defect: the axial axis was a default and the record read like measurement."""

    verdict = make_assembly._collision_verdict(
        [],
        pairs=3,
        planned=[],
        stated_interference_fits=0,
        derived_parts=["hub", "shaft"],
        skipped_mates=[],
        unjoined_parts=[],
        repeated_keys=[],
    )

    assert verdict.get("derived_pose_axial_position") is not None, sorted(verdict)


def test_the_statement_names_what_was_assumed():
    """"Assumed" without naming the axis is no more auditable than silence."""

    verdict = make_assembly._collision_verdict(
        [],
        pairs=3,
        planned=[],
        stated_interference_fits=0,
        derived_parts=["hub"],
        skipped_mates=[],
        unjoined_parts=[],
        repeated_keys=[],
    )
    text = str(verdict.get("derived_pose_axial_position"))

    assert "axial" in text.lower()
    assert "assum" in text.lower()


def test_a_run_that_derived_nothing_claims_nothing():
    """A field asserting an assumption on a run with no derived pose is a false statement."""

    verdict = make_assembly._collision_verdict(
        [],
        pairs=3,
        planned=[],
        stated_interference_fits=0,
        derived_parts=[],
        skipped_mates=[],
        unjoined_parts=[],
        repeated_keys=[],
    )

    assert "derived_pose_axial_position" not in verdict


def test_every_site_that_reports_a_derived_pose_states_the_assumption():
    """`poses_derived_from_mates` is reported at four sites, and one of them is not enough.

    That field's own comment records the precedent: it was written on two failure branches
    only, so the verdict a successful placement produced omitted it, and a reader could not
    tell "none derived" from "not recorded". A statement added to a single site rebuilds
    exactly that defect one field over.
    """

    import inspect

    source = inspect.getsource(make_assembly)

    reporting = source.count('"poses_derived_from_mates": sorted(derived_parts)')
    stating = source.count("_axial_assumption_record(derived_parts)")

    assert reporting > 1, reporting
    assert stating == reporting, (stating, reporting)


def test_the_existing_derived_list_is_untouched():
    """The two facts are separate: which parts were derived, and what was assumed of them."""

    verdict = make_assembly._collision_verdict(
        [],
        pairs=3,
        planned=[],
        stated_interference_fits=0,
        derived_parts=["shaft", "hub"],
        skipped_mates=[],
        unjoined_parts=[],
        repeated_keys=[],
    )

    assert verdict["poses_derived_from_mates"] == ["hub", "shaft"]
